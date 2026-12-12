"""Focused CLI tests for ``--frax-contact-mode`` validation and override propagation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from hhtools.cli import retarget as retarget_cli
from hhtools.retarget import calibration, frax_backend
from hhtools.retarget.frax_backend import config as frax_config_mod
from hhtools.robot import loader, registry, retarget_profile
from hhtools.robot.base import RobotPreset

_RUNNER = CliRunner()
_CLI_ENV = {"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "200"}
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


@dataclass(frozen=True)
class _FakePipelineConfig:
    joint_limit_weight: float = 10.0
    smooth_joint_filter_weight: float = 0.0
    max_joint_velocity: float = 0.0
    apply_feet_stabilizer: bool = False


def _plain_output(text: str) -> str:
    return " ".join(_ANSI_RE.sub("", text).split())


def _invoke(args: list[str]):
    return _RUNNER.invoke(retarget_cli.app, args, env=_CLI_ENV)


def _command_prefix(command: str, clip: Path, out: Path) -> list[str]:
    if command == "run":
        return ["run", str(clip), "--robot", "test_robot", "-o", str(out), "--backend", "frax"]
    return [
        "interaction-mesh",
        "run",
        str(clip),
        "--robot",
        "test_robot",
        "-o",
        str(out),
        "--solver",
        "frax",
    ]


@pytest.mark.parametrize("help_args", [["run", "--help"], ["interaction-mesh", "run", "--help"]])
def test_help_exposes_frax_contact_mode(help_args: list[str]) -> None:
    result = _invoke(help_args)
    assert result.exit_code == 0
    assert "--frax-contact-mode" in _plain_output(result.output)


@pytest.mark.parametrize("command", ["run", "interaction-mesh"])
@pytest.mark.parametrize("bad_mode", ["bogus", ""])
def test_invalid_frax_contact_mode_rejected(
    tmp_path: Path,
    command: str,
    bad_mode: str,
) -> None:
    clip = tmp_path / "clip.npz"
    out = tmp_path / "out.csv"
    args = [*_command_prefix(command, clip, out), "--frax-contact-mode", bad_mode]
    result = _invoke(args)
    output = _plain_output(result.output)
    assert result.exit_code == 2
    assert "--frax-contact-mode" in output
    assert "off" in output
    assert "support" in output
    assert "hierarchical" in output


@pytest.mark.parametrize("command,other", [("run", "newton"), ("interaction-mesh", "osqp")])
def test_reject_non_frax(tmp_path, command, other):
    args = _command_prefix(command, tmp_path / "clip.npz", tmp_path / "out.csv")
    args[-1] = other
    result = _invoke([*args, "--frax-contact-mode", "support"])
    assert result.exit_code == 2
    assert "--frax-contact-mode requires" in _plain_output(result.output)


@pytest.mark.parametrize("command", ["run", "interaction-mesh"])
@pytest.mark.parametrize("mode", [None, "off", "support", "hierarchical"])
def test_contact_overrides(monkeypatch, tmp_path, command, mode):
    """Stop at config resolution so no dependency on FRAX, MJCF, or motion files is needed."""
    clip = tmp_path / "clip.npz"
    clip.touch()
    preset = RobotPreset(
        name="test_robot",
        display_name="Test Robot",
        root_dir=tmp_path,
        urdf_path=tmp_path / "robot.urdf",
        meta={"retarget": {"frax": {"profile": "emr", "contact_mode": "support"}}},
    )
    monkeypatch.setattr(registry, "get", lambda name: preset)
    monkeypatch.setattr(loader, "load_robot", lambda p: SimpleNamespace(preset=p))
    monkeypatch.setattr(calibration, "resolve_preset_calibration_file", lambda p, ref: clip)
    monkeypatch.setattr(calibration, "load_calibration", lambda p: SimpleNamespace())
    monkeypatch.setattr(
        retarget_profile, "build_pipeline_config_for_preset", lambda *a, **k: _FakePipelineConfig()
    )
    monkeypatch.setattr(frax_backend, "missing_frax_dependencies", lambda: [])
    monkeypatch.setattr(frax_backend, "frax_available", lambda: True)
    resolve = frax_config_mod.frax_config_for_preset
    captured = {}

    def capture(p, **kwargs):
        captured.update(kwargs)
        assert resolve(p, **kwargs).contact_mode == (mode or "support")
        raise ValueError("configuration checked")

    monkeypatch.setattr(frax_backend, "frax_config_for_preset", capture)
    monkeypatch.setattr(frax_config_mod, "frax_config_for_preset", capture)
    args = _command_prefix(command, clip, tmp_path / "out.csv")
    args += ["--frax-profile", "emr"]
    if mode is not None:
        args += ["--frax-contact-mode", mode.upper()]
    result = _invoke(args)
    assert result.exit_code == 2
    assert "configuration checked" in _plain_output(result.output)
    assert captured.get("contact_mode") == mode
    assert ("contact_mode" in captured) == (mode is not None)
