from pathlib import Path
import os
import socket
import threading
import time
import webbrowser

import click
import requests
import uvicorn

from frank1q22.dispatcher.logging import configure_logging
from frank1q22.dispatcher.scheduler.loop import DispatcherLoop
from frank1q22.server import db


@click.group()
def main():
    """CyberCTF Agent solver for fact-graph CTF workflows."""


@main.command()
@click.option("--host", default="127.0.0.1", show_default=True, help="Bind host")
@click.option("--port", default=8000, show_default=True, help="Bind port")
@click.option(
    "--db-path",
    type=click.Path(),
    default=str(db.DEFAULT_DB),
    show_default=True,
    help="SQLite database path",
)
@click.option("--log-level", default="info", show_default=True, help="Uvicorn log level")
@click.option("--access-log/--no-access-log", default=True, show_default=True, help="Enable Uvicorn access log")
def serve(host: str, port: int, db_path: str, log_level: str, access_log: bool):
    """Start the CyberCTF Agent API server."""
    _assert_bind_available(host, port)
    db.configure(Path(db_path))
    from frank1q22.server.app import app

    uvicorn.run(
        app,
        host=host,
        port=port,
        log_level=log_level.lower(),
        access_log=access_log,
    )


@main.command()
@click.option(
    "--config",
    "config_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    required=True,
    help="Dispatcher config path",
)
@click.option("--once", is_flag=True, help="Run one scheduling iteration and exit")
@click.option(
    "--startup-healthcheck-only",
    is_flag=True,
    help="Run startup worker healthchecks and exit",
)
@click.option("--log-level", default="INFO", show_default=True, help="Log level")
def dispatch(config_path: Path, once: bool, startup_healthcheck_only: bool, log_level: str):
    """Run the CyberCTF Agent dispatcher."""
    configure_logging(log_level, bare=startup_healthcheck_only)
    loop = DispatcherLoop(config_path)
    try:
        if startup_healthcheck_only:
            loop.run_startup_healthchecks_only()
            return
        loop.run(once=once)
    except RuntimeError as exc:
        raise click.ClickException(str(exc)) from exc


@main.command()
@click.option("--host", default="127.0.0.1", show_default=True, help="Bind host")
@click.option("--port", default=8000, show_default=True, help="Bind port")
@click.option(
    "--config",
    "config_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=Path("dispatch.yaml"),
    show_default=True,
    help="Dispatcher config path",
)
@click.option(
    "--db-path",
    type=click.Path(),
    default=str(db.DEFAULT_DB),
    show_default=True,
    help="SQLite database path",
)
@click.option(
    "--server-url",
    default=None,
    help="Server URL injected into the dispatcher. Defaults to the local UI URL.",
)
@click.option("--open-ui/--no-open-ui", default=True, show_default=True, help="Open the web UI after startup")
@click.option("--log-level", default="INFO", show_default=True, help="Dispatcher log level")
@click.option("--uvicorn-log-level", default="info", show_default=True, help="Uvicorn log level")
@click.option("--access-log/--no-access-log", default=True, show_default=True, help="Enable Uvicorn access log")
def run(
    host: str,
    port: int,
    config_path: Path,
    db_path: str,
    server_url: str | None,
    open_ui: bool,
    log_level: str,
    uvicorn_log_level: str,
    access_log: bool,
):
    """Start the API server, dispatcher, and web UI together."""
    _assert_bind_available(host, port)
    ui_url = _local_ui_url(host, port)
    os.environ["FRANK1Q22_SERVER_URL"] = (server_url or ui_url).rstrip("/")
    os.environ["CAIRN_SERVER_URL"] = os.environ["FRANK1Q22_SERVER_URL"]

    db.configure(Path(db_path))
    configure_logging(log_level)
    dispatcher = DispatcherLoop(config_path)
    dispatcher_errors: list[BaseException] = []

    from frank1q22.server.app import app

    uvicorn_config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level=uvicorn_log_level.lower(),
        access_log=access_log,
    )
    server = uvicorn.Server(uvicorn_config)

    def run_dispatcher() -> None:
        try:
            dispatcher.run()
        except BaseException as exc:
            dispatcher_errors.append(exc)
            click.echo(f"dispatcher stopped: {exc}", err=True)
            server.should_exit = True

    dispatcher_thread = threading.Thread(
        target=run_dispatcher,
        name="cyberagent-dispatcher",
        daemon=True,
    )
    dispatcher_thread.start()

    if open_ui:
        threading.Thread(
            target=_open_browser_when_ready,
            args=(ui_url,),
            name="cyberagent-open-ui",
            daemon=True,
        ).start()

    click.echo(f"CyberCTF Agent UI: {ui_url}")
    click.echo("Press Ctrl+C to stop server and dispatcher.")
    try:
        server.run()
    finally:
        dispatcher.stop()
        dispatcher_thread.join(timeout=30)

    if dispatcher_errors:
        raise click.ClickException(str(dispatcher_errors[0]))


@main.command()
@click.option("--server", default=None, help="Server URL. Defaults to FRANK1Q22_SERVER_URL, a legacy server URL alias, or http://127.0.0.1:8000")
@click.option("--title", required=True, help="Challenge title")
@click.option("--origin", required=True, help="Challenge entrypoint, files, URL, IP, port, or local path")
@click.option(
    "--goal",
    default="Find and verify the CTF flag. Record the exact flag, exploitation path, and evidence.",
    show_default=True,
    help="Goal statement for the challenge",
)
@click.option("--hint", multiple=True, help="Operator hint. Can be passed more than once")
def solve(server: str | None, title: str, origin: str, goal: str, hint: tuple[str, ...]):
    """Create a CTF solving project."""
    base_url = _server_url(server)
    payload = {
        "title": title,
        "origin": origin,
        "goal": goal,
        "hints": [{"content": item, "creator": "operator"} for item in hint],
    }
    response = requests.post(f"{base_url}/projects", json=payload, timeout=30)
    _raise_for_response(response)
    data = response.json()
    project = data["project"]
    click.echo(f"created {project['id']} status={project['status']} title={project['title']}")


@main.command()
@click.option("--server", default=None, help="Server URL. Defaults to FRANK1Q22_SERVER_URL, a legacy server URL alias, or http://127.0.0.1:8000")
def status(server: str | None):
    """List CTF solving projects."""
    base_url = _server_url(server)
    response = requests.get(f"{base_url}/projects", timeout=30)
    _raise_for_response(response)
    for project in response.json():
        click.echo(
            f"{project['id']} {project['status']} "
            f"facts={project['fact_count']} intents={project['intent_count']} "
            f"open={project['unclaimed_intent_count']} title={project['title']}"
        )


@main.command()
@click.argument("project_id")
@click.option("--server", default=None, help="Server URL. Defaults to FRANK1Q22_SERVER_URL, a legacy server URL alias, or http://127.0.0.1:8000")
def show(project_id: str, server: str | None):
    """Show a project graph summary."""
    base_url = _server_url(server)
    response = requests.get(f"{base_url}/projects/{project_id}", timeout=30)
    _raise_for_response(response)
    data = response.json()
    project = data["project"]
    click.echo(f"{project['id']} {project['status']} title={project['title']}")
    click.echo("facts:")
    for fact in data["facts"]:
        click.echo(f"  {fact['id']}: {_one_line(fact['description'])}")
    click.echo("open intents:")
    for intent in data["intents"]:
        if intent.get("to") is None:
            click.echo(f"  {intent['id']}: {_one_line(intent['description'])}")


@main.command("hint")
@click.argument("project_id")
@click.argument("content")
@click.option("--server", default=None, help="Server URL. Defaults to FRANK1Q22_SERVER_URL, a legacy server URL alias, or http://127.0.0.1:8000")
def add_hint(project_id: str, content: str, server: str | None):
    """Add an operator hint to a running CTF project."""
    base_url = _server_url(server)
    payload = {"content": content, "creator": "operator"}
    response = requests.post(f"{base_url}/projects/{project_id}/hints", json=payload, timeout=30)
    _raise_for_response(response)
    data = response.json()
    click.echo(f"added hint {data['id']} to {project_id}")


@main.command("trace-report")
@click.argument("trace_path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--project", "project_id", default=None, help="Only aggregate spans for this project id")
def trace_report(trace_path: Path, project_id: str | None):
    """Aggregate a dispatcher trace JSONL into solve-rate and cost stats.

    The dispatcher writes one JSON span per finished task when runtime.trace_path
    is set. This turns that raw log into per-outcome / per-task-type / per-worker
    counts plus duration percentiles, so A/B and budget questions can be answered
    offline without a separate analytics stack.
    """
    import json

    spans: list[dict] = []
    for line_no, raw in enumerate(trace_path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        try:
            span = json.loads(line)
        except json.JSONDecodeError:
            click.echo(f"skipping malformed line {line_no}", err=True)
            continue
        if project_id and span.get("project_id") != project_id:
            continue
        spans.append(span)

    if not spans:
        click.echo("no spans matched")
        return

    def _tally(key: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        for span in spans:
            value = str(span.get(key, "unknown"))
            counts[value] = counts.get(value, 0) + 1
        return counts

    def _percentile(values: list[int], pct: float) -> int:
        if not values:
            return 0
        ordered = sorted(values)
        idx = min(len(ordered) - 1, int(round((pct / 100.0) * (len(ordered) - 1))))
        return ordered[idx]

    durations = [int(span.get("duration_ms", 0)) for span in spans]

    click.echo(f"spans: {len(spans)}" + (f" (project={project_id})" if project_id else ""))
    click.echo(f"duration_ms: p50={_percentile(durations, 50)} p95={_percentile(durations, 95)} max={max(durations)}")
    for label, key in (("outcome", "outcome"), ("task_type", "task_type"), ("worker", "worker_name")):
        click.echo(f"by {label}:")
        for name, count in sorted(_tally(key).items(), key=lambda kv: (-kv[1], kv[0])):
            click.echo(f"  {name}: {count}")


def _server_url(server: str | None) -> str:
    value = server or os.environ.get("FRANK1Q22_SERVER_URL") or os.environ.get("CAIRN_SERVER_URL") or "http://127.0.0.1:8000"
    return value.rstrip("/")


def _local_ui_url(host: str, port: int) -> str:
    display_host = host
    if host in {"0.0.0.0", "::"}:
        display_host = "127.0.0.1"
    if ":" in display_host and not display_host.startswith("["):
        display_host = f"[{display_host}]"
    return f"http://{display_host}:{port}"


def _assert_bind_available(host: str, port: int) -> None:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise click.ClickException(f"cannot resolve bind host {host!r}: {exc}") from exc
    errors: list[OSError] = []
    for family, socktype, proto, _, sockaddr in infos:
        with socket.socket(family, socktype, proto) as sock:
            try:
                sock.bind(sockaddr)
                return
            except OSError as exc:
                errors.append(exc)
    detail = errors[0] if errors else "unknown socket error"
    raise click.ClickException(
        f"port {host}:{port} is already in use or cannot be bound ({detail}). "
        f"Stop the old process or start with --port {port + 1}."
    )


def _open_browser_when_ready(url: str) -> None:
    for _ in range(80):
        try:
            response = requests.get(url, timeout=0.5)
            if response.ok:
                break
        except requests.RequestException:
            time.sleep(0.25)
    webbrowser.open(url)


def _raise_for_response(response: requests.Response) -> None:
    if response.ok:
        return
    raise click.ClickException(f"HTTP {response.status_code}: {response.text}")


def _one_line(value: str, limit: int = 160) -> str:
    text = " ".join(value.split())
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."
