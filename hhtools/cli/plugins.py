"""Inspect opt-in solver entry points."""

import json
from pathlib import Path

import typer

from hhtools.plugins import list_plugins

app = typer.Typer(no_args_is_help=True)


@app.callback()
def plugins() -> None:
    """Inspect installed solver plugins and the server allowlist."""


@app.command("list")
def list_command(
    as_json: bool = typer.Option(False, "--json", help="Print machine-readable metadata."),
    remote: bool = typer.Option(False, "--remote", help="Show only server-approved solvers."),
) -> None:
    """Report streaming and clip solvers, including unavailable installations."""
    rows = list_plugins(remote=remote)
    if as_json:
        typer.echo(json.dumps(rows, indent=2))
        return
    for item in rows:
        capabilities = ", ".join(k for k in ("stream", "offline") if item.get(k))
        status = item["reason"] or "available"
        typer.echo(f"{item['id']} {item.get('version', '?')} [{capabilities}] {status}")


@app.command("run")
def run_command(
    motion: Path = typer.Argument(..., exists=True, dir_okay=False),
    backend: str = typer.Option(..., "--backend", help="ID of an installed clip solver."),
    robot: str = typer.Option(..., "--robot", "-r", help="Robot preset or URDF."),
    output: Path = typer.Option(..., "--output", "-o", dir_okay=False),
    skeleton: str = typer.Option("", "--skeleton", help="Source skeleton ID."),
) -> None:
    """Run one clip through the offline plugin contract and export the validated result."""
    from hhtools.cli.retarget import _load_motion_any, _validate_cli_output_against_inputs
    from hhtools.cli.teleop import (
        _collect_robot_protected_paths,
        _load_robot_arg,
        _save_teleop_trajectory,
    )
    from hhtools.plugins import PluginError, run_offline

    fmt = output.suffix.lower().lstrip(".")
    if fmt not in ("npz", "csv", "pkl"):
        raise typer.BadParameter("choose an output ending in .npz, .csv or .pkl")
    model = _load_robot_arg(robot)
    _validate_cli_output_against_inputs(
        [motion, *_collect_robot_protected_paths(robot, model)], output, fmt, output_is_file=True
    )
    try:
        result = run_offline(backend, _load_motion_any(motion), model, skeleton=skeleton)
    except PluginError as exc:
        raise typer.BadParameter(str(exc)) from exc
    _save_teleop_trajectory(result, model, output, fmt, backend=backend)
    typer.echo(f"{backend} wrote {result.num_frames} frames to {output}")


@app.command("tasks")
def tasks_command(
    names: list[str] = typer.Argument(..., help="Trusted installed task IDs."),
    worker: Path | None = typer.Option(None, "--worker", exists=True, dir_okay=False),
) -> None:
    """Export a controller-ready JSON manifest for explicitly named worker plugins."""
    from .remote import export_tasks

    try:
        plugins = export_tasks(names, worker)
    except (ValueError, AttributeError, TypeError, KeyError, OSError) as exc:
        raise typer.BadParameter("expected a unique installed task with a valid manifest") from exc
    typer.echo(json.dumps({"plugins": plugins}, indent=2))
