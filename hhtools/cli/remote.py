"""Launch the optional remote runtime without importing it in core-only installs."""

from __future__ import annotations

from pathlib import Path

import typer

app = typer.Typer(no_args_is_help=True)


@app.command()
def serve(config: Path, port: int = typer.Option(8010, min=1, max=65535)) -> None:
    """Serve the research console on loopback. Put HTTPS in front for remote access."""
    import uvicorn

    from hhtools.remote.workspace import Workspace, build_app

    settings = Workspace.model_validate_json(config.read_bytes())
    uvicorn.run(build_app(settings), host="127.0.0.1", port=port, proxy_headers=False)


@app.command()
def worker(config: Path, once: bool = False) -> None:
    """Poll for eligible jobs on one assigned node slot."""
    from hhtools.remote.worker import WorkerConfig, run

    run(WorkerConfig.model_validate_json(config.read_bytes()), once=once)


@app.command("init")
def initialize(
    directory: Path,
    asset: Path = typer.Option(..., exists=True, dir_okay=False),
    robot: str | None = None,
    skeleton: str | None = None,
    replay_xml: Path | None = typer.Option(None, exists=True, dir_okay=False),
    rtc: bool = False,
    port: int = typer.Option(8010, min=1, max=65535),
) -> None:
    """Create an isolated local CPU workspace. Existing directories are never overwritten."""
    import json
    import secrets
    import time
    from typing import Any

    from hhtools.remote.auth import token_digest
    from hhtools.remote.worker import WorkerConfig
    from hhtools.remote.workspace import Workspace

    root = directory.absolute()
    if root.exists():
        raise typer.BadParameter("choose a new directory")
    project = "research"
    subject = "node1"
    assets = {"clip": str(asset.resolve())}
    tasks: dict[str, Any] = {"inspect": {"assets": assets}}
    if robot:
        tasks["retarget"] = {
            "assets": assets,
            "settings": {"robot": robot, "skeleton": skeleton},
        }
    user_key = secrets.token_urlsafe(32)
    worker_key = secrets.token_urlsafe(32)
    now = int(time.time())
    control = Workspace.model_validate(
        dict(
            database=root / "jobs.sqlite",
            artifact_root=root / "artifacts",
            projects={
                project: {
                    "tasks": {kind: ["clip"] for kind in tasks},
                    "backends": ["frax"] if robot else [],
                    "replay_xml": replay_xml.resolve() if replay_xml else None,
                }
            },
            credentials=[
                {
                    "project": project,
                    "subject": "researcher",
                    "role": "user",
                    "token_sha256": token_digest(user_key),
                    "expires_at": now + 12 * 3600,
                },
                {
                    "project": project,
                    "subject": subject,
                    "role": "worker",
                    "token_sha256": token_digest(worker_key),
                    "expires_at": now + 7 * 86400,
                    "resources": ["cpu:0"],
                },
            ],
            rtc={"scenes": {"demo": {"projects": [project]}}} if rtc or replay_xml else None,
        )
    )
    node = WorkerConfig(
        server=f"http://127.0.0.1:{port}",
        token_file=root / "worker.token",
        project=project,
        worker_id=subject,
        resource="cpu:0",
        tasks=tasks,
        state_dir=root / "node",
        artifact_root=control.artifact_root,
    )
    root.mkdir(parents=True, mode=0o700)
    control.artifact_root.mkdir(mode=0o700)
    for name, value in {
        "server.json": json.dumps(control.model_dump(mode="json", exclude_none=True), indent=2),
        "worker.json": node.model_dump_json(indent=2, exclude_none=True),
        "user.token": user_key,
        "worker.token": worker_key,
    }.items():
        path = root / name
        with path.open("x", encoding="utf-8") as file:
            path.chmod(0o600)
            file.write(value + "\n")
    typer.echo(f"Workspace created in {root}. Keep *.token private.")


def export_tasks(names: list[str], worker: Path | None) -> dict:
    """Resolve only named worker contracts for the plugin inspector."""
    from hhtools.remote.worker import export_manifests

    return export_manifests(names, worker)
