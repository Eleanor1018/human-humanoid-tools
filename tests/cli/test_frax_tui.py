"""Tests for the interactive FRAX/EMR Rich TUI launcher (``hhtools.cli.tui``)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import typer
from typer.testing import CliRunner

from hhtools.cli import tui
from hhtools.robot.registry import list_presets_in_root_readonly

_MINIMAL_URDF = """<?xml version="1.0"?>
<robot name="{name}">
  <link name="pelvis"/>
</robot>
"""

_LAFAN_BVH_HEADER = """HIERARCHY
ROOT Hips
{
  OFFSET 0.0 0.0 0.0
  CHANNELS 6 Xposition Yposition Zposition Zrotation Xrotation Yrotation
  JOINT LeftUpLeg
  {
    OFFSET -0.1 0.0 0.0
    CHANNELS 3 Zrotation Xrotation Yrotation
    JOINT LeftLeg
    {
      OFFSET 0.0 -0.4 0.0
      CHANNELS 3 Zrotation Xrotation Yrotation
      JOINT LeftFoot
      {
        OFFSET 0.0 -0.4 0.0
        CHANNELS 3 Zrotation Xrotation Yrotation
        End Site
        {
          OFFSET 0.0 0.0 0.1
        }
      }
    }
  }
}
MOTION
Frames: 0
Frame Time: 0.033333
"""

_XSENS_BVH_HEADER = """HIERARCHY
ROOT Hips
{
  OFFSET 0.0 0.0 0.0
  CHANNELS 6 Xposition Yposition Zposition Zrotation Xrotation Yrotation
  JOINT Chest
  {
    OFFSET 0.0 0.2 0.0
    CHANNELS 3 Zrotation Xrotation Yrotation
    JOINT Chest4
    {
      OFFSET 0.0 0.2 0.0
      CHANNELS 3 Zrotation Xrotation Yrotation
      End Site
      {
        OFFSET 0.0 0.1 0.0
      }
    }
  }
  JOINT LeftHip
  {
    OFFSET -0.1 0.0 0.0
    CHANNELS 3 Zrotation Xrotation Yrotation
    JOINT LeftKnee
    {
      OFFSET 0.0 -0.4 0.0
      CHANNELS 3 Zrotation Xrotation Yrotation
      JOINT LeftAnkle
      {
        OFFSET 0.0 -0.4 0.0
        CHANNELS 3 Zrotation Xrotation Yrotation
        End Site
        {
          OFFSET 0.0 0.0 0.1
        }
      }
    }
  }
  JOINT RightHip
  {
    OFFSET 0.1 0.0 0.0
    CHANNELS 3 Zrotation Xrotation Yrotation
    End Site
    {
      OFFSET 0.0 -0.4 0.0
    }
  }
}
MOTION
Frames: 0
Frame Time: 0.033333
"""


@dataclass(frozen=True)
class TuiTestEnv:
    """Isolated temporary workspace containing robot presets and motion fixtures."""

    root: Path
    robots_dir: Path
    lafan_clip: Path
    xsens_clip: Path
    plain_npz: Path
    object_scene_npz: Path
    terrain_scene_npz: Path
    batch_dir: Path
    out_dir: Path


def _write_calibration(robot_dir: Path, robot_name: str, reference: str) -> None:
    content = (
        f"robot: {robot_name}\n"
        f"reference: {reference}\n"
        "calibrated_joint_q: {}\n"
        "notes: test fixture\n"
    )
    (robot_dir / f"retarget_calibration_{reference}.yaml").write_text(content, encoding="utf-8")


@pytest.fixture
def tui_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TuiTestEnv:
    """Create isolated robot presets, calibrations, and synthetic motion files."""
    monkeypatch.setenv("HHTOOLS_ROBOT_DIR", str(tmp_path / "user_robots"))
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("COLUMNS", "150")

    robots_dir = tmp_path / "robots"
    g1_dir = robots_dir / "demo_g1"
    g1_dir.mkdir(parents=True)
    (g1_dir / "demo_g1.urdf").write_text(_MINIMAL_URDF.format(name="demo_g1"), encoding="utf-8")
    (g1_dir / "robot.yaml").write_text(
        "name: demo_g1\ndisplay_name: Demo G1\nurdf: demo_g1.urdf\n",
        encoding="utf-8",
    )
    for ref in ("lafan_bvh", "xsens_mocap", "smpl"):
        _write_calibration(g1_dir, "demo_g1", ref)

    rp1_dir = robots_dir / "demo_rp1"
    rp1_dir.mkdir(parents=True)
    (rp1_dir / "demo_rp1.urdf").write_text(_MINIMAL_URDF.format(name="demo_rp1"), encoding="utf-8")
    (rp1_dir / "robot.yaml").write_text(
        "name: demo_rp1\ndisplay_name: Demo RP1\nurdf: demo_rp1.urdf\n",
        encoding="utf-8",
    )
    _write_calibration(rp1_dir, "demo_rp1", "lafan_bvh")

    missing_dir = robots_dir / "missing_urdf_bot"
    missing_dir.mkdir(parents=True)
    (missing_dir / "robot.yaml").write_text(
        "name: missing_urdf_bot\ndisplay_name: Missing URDF\nurdf: missing.urdf\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        tui,
        "discover_robots",
        lambda: list_presets_in_root_readonly(robots_dir),
    )

    motions_dir = tmp_path / "motions"
    lafan_clip = motions_dir / "LAFAN" / "dance1_subject2.bvh"
    lafan_clip.parent.mkdir(parents=True)
    lafan_clip.write_text(_LAFAN_BVH_HEADER, encoding="utf-8")

    xsens_clip = motions_dir / "Xsens_mocap" / "walk.bvh"
    xsens_clip.parent.mkdir(parents=True)
    xsens_clip.write_text(_XSENS_BVH_HEADER, encoding="utf-8")

    plain_npz = motions_dir / "flat_clip.npz"
    np.savez(plain_npz, positions=np.zeros((2, 1, 3), dtype=np.float32))

    object_scene_npz = motions_dir / "carry_box.npz"
    np.savez(
        object_scene_npz,
        positions=np.zeros((2, 1, 3), dtype=np.float32),
        objects_names=np.array(["box"]),
    )

    terrain_scene_npz = motions_dir / "stairs.npz"
    np.savez(terrain_scene_npz, positions=np.zeros((2, 1, 3), dtype=np.float32))
    (motions_dir / "stairs_terrain.obj").write_text("v 0 0 0\n", encoding="utf-8")

    batch_dir = motions_dir / "batch"
    batch_dir.mkdir(parents=True)
    (batch_dir / "clip_a.bvh").write_text(_LAFAN_BVH_HEADER, encoding="utf-8")
    (batch_dir / "clip_b.bvh").write_text(_LAFAN_BVH_HEADER, encoding="utf-8")

    out_dir = tmp_path / "outputs"
    out_dir.mkdir(parents=True)

    return TuiTestEnv(
        root=tmp_path,
        robots_dir=robots_dir,
        lafan_clip=lafan_clip,
        xsens_clip=xsens_clip,
        plain_npz=plain_npz,
        object_scene_npz=object_scene_npz,
        terrain_scene_npz=terrain_scene_npz,
        batch_dir=batch_dir,
        out_dir=out_dir,
    )


def _patch_subprocess(
    monkeypatch: pytest.MonkeyPatch,
    *,
    returncode: int = 0,
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def _fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append({"argv": list(argv), "kwargs": dict(kwargs)})
        return subprocess.CompletedProcess(args=argv, returncode=returncode)

    monkeypatch.setattr(tui.subprocess, "run", _fake_run)
    return calls


# --------------------------------------------------------------------------- help & mounting


def test_help_is_readable_and_subcommand_mountable(tui_env: TuiTestEnv) -> None:
    runner = CliRunner()
    direct = runner.invoke(tui.app, ["--help"])
    assert direct.exit_code == 0
    for token in (
        "--dry-run",
        "--json",
        "--contact-mode",
        "--window-repair",
        "--calibration-reference",
    ):
        assert token in direct.output

    parent = typer.Typer()
    parent.add_typer(tui.app, name="tui", help="Interactive FRAX/EMR retarget TUI.")
    mounted_help = runner.invoke(parent, ["tui", "--help"])
    assert mounted_help.exit_code == 0
    assert "--dry-run" in mounted_help.output

    out_file = tui_env.out_dir / "mounted.npz"
    mounted_dry = runner.invoke(
        parent,
        [
            "tui",
            "--dry-run",
            "--json",
            "--input",
            str(tui_env.lafan_clip),
            "--robot",
            "demo_g1",
            "--output",
            str(out_file),
        ],
    )
    assert mounted_dry.exit_code == 0
    payload = json.loads(mounted_dry.stdout)
    assert payload["kind"] == "hhtools_tui_launch"
    assert payload["frax_contact_mode"] == "support"


# --------------------------------------------------------------------------- dry-run & JSON


def test_dry_run_json_defaults_and_lafan_inference(
    tui_env: TuiTestEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_subprocess(monkeypatch)
    out_file = tui_env.out_dir / "dance_g1.npz"
    runner = CliRunner()
    result = runner.invoke(
        tui.app,
        [
            "--dry-run",
            "--json",
            "--input",
            str(tui_env.lafan_clip),
            "--robot",
            "demo_g1",
            "--output",
            str(out_file),
        ],
    )
    assert result.exit_code == 0
    assert not calls

    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["schema_version"] == "1.0"
    assert payload["kind"] == "hhtools_tui_launch"
    assert payload["dry_run"] is True
    assert payload["backend"] == "frax"
    assert payload["frax_profile"] == "emr"
    assert payload["frax_contact_mode"] == "support"
    assert payload["window_repair"] is False
    assert payload["calibration_reference"] == "lafan_bvh"
    assert payload["calibration_inferred"] is True
    assert payload["calibration_found"] is True
    assert payload["effective_mode"] == "flat"
    assert payload["will_overwrite"] is False

    argv = payload["argv"]
    assert argv[:5] == [sys.executable, "-m", "hhtools", "retarget", "run"]
    assert argv[5] == os.path.abspath(str(tui_env.lafan_clip))
    assert "--backend" in argv and argv[argv.index("--backend") + 1] == "frax"
    assert "--frax-profile" in argv and argv[argv.index("--frax-profile") + 1] == "emr"
    assert "--frax-contact-mode" in argv
    assert argv[argv.index("--frax-contact-mode") + 1] == "support"
    assert "--no-window-repair" in argv
    assert "--window-repair" not in argv
    assert argv[argv.index("--calibration-reference") + 1] == "lafan_bvh"


def test_dry_run_json_xsens_inference_and_explicit_override(tui_env: TuiTestEnv) -> None:
    runner = CliRunner()
    out_file = tui_env.out_dir / "walk_g1.npz"

    inferred = runner.invoke(
        tui.app,
        [
            "--dry-run",
            "--json",
            "--input",
            str(tui_env.xsens_clip),
            "--robot",
            "demo_g1",
            "--output",
            str(out_file),
        ],
    )
    assert inferred.exit_code == 0
    inferred_payload = json.loads(inferred.stdout)
    assert inferred_payload["calibration_reference"] == "xsens_mocap"
    assert inferred_payload["calibration_inferred"] is True
    assert inferred_payload["calibration_found"] is True

    explicit = runner.invoke(
        tui.app,
        [
            "--dry-run",
            "--json",
            "--input",
            str(tui_env.xsens_clip),
            "--robot",
            "demo_g1",
            "--calibration-reference",
            "smpl",
            "--output",
            str(out_file),
        ],
    )
    assert explicit.exit_code == 0
    explicit_payload = json.loads(explicit.stdout)
    assert explicit_payload["calibration_reference"] == "smpl"
    assert explicit_payload["calibration_inferred"] is False

    # Stem hints and BVH headers work outside named dataset folders; plain NPZ defaults to smpl.
    stem_xsens = tui_env.root / "xsens_walk.bvh"
    stem_xsens.write_text("", encoding="utf-8")
    assert tui.infer_calibration_reference(stem_xsens)[0] == "xsens_mocap"
    header_xsens = tui_env.root / "generic_clip.bvh"
    header_xsens.write_text(_XSENS_BVH_HEADER, encoding="utf-8")
    assert tui.infer_calibration_reference(header_xsens)[0] == "xsens_mocap"
    stem_lafan = tui_env.root / "lafan_dance.bvh"
    stem_lafan.write_text("", encoding="utf-8")
    assert tui.infer_calibration_reference(stem_lafan)[0] == "lafan_bvh"
    assert tui.infer_calibration_reference(tui_env.plain_npz)[0] == "smpl"


def test_dry_run_json_explicit_legacy_resolves_off_and_flat_hierarchical(
    tui_env: TuiTestEnv,
) -> None:
    runner = CliRunner()
    out_file = tui_env.out_dir / "out.npz"

    legacy = runner.invoke(
        tui.app,
        [
            "--dry-run",
            "--json",
            "--input",
            str(tui_env.lafan_clip),
            "--robot",
            "demo_g1",
            "--output",
            str(out_file),
            "--frax-profile",
            "legacy",
        ],
    )
    assert legacy.exit_code == 0
    legacy_payload = json.loads(legacy.stdout)
    assert legacy_payload["frax_profile"] == "legacy"
    assert legacy_payload["frax_contact_mode"] == "off"
    assert legacy_payload["argv"][legacy_payload["argv"].index("--frax-profile") + 1] == "legacy"
    assert legacy_payload["argv"][legacy_payload["argv"].index("--frax-contact-mode") + 1] == "off"

    hier = runner.invoke(
        tui.app,
        [
            "--dry-run",
            "--json",
            "--input",
            str(tui_env.lafan_clip),
            "--robot",
            "demo_g1",
            "--output",
            str(out_file),
            "--mode",
            "flat",
            "--contact-mode",
            "hierarchical",
            "--window-repair",
        ],
    )
    assert hier.exit_code == 0
    hier_payload = json.loads(hier.stdout)
    assert hier_payload["frax_contact_mode"] == "hierarchical"
    assert hier_payload["window_repair"] is True
    assert "--window-repair" in hier_payload["argv"]
    assert "--no-window-repair" not in hier_payload["argv"]


def test_dry_run_rich_and_help_respect_no_color(
    tui_env: TuiTestEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    runner = CliRunner()

    help_res = runner.invoke(tui.app, ["--help"])
    assert help_res.exit_code == 0
    assert "\x1b[" not in help_res.output

    out_file = tui_env.out_dir / "plain_out.npz"
    dry_res = runner.invoke(
        tui.app,
        [
            "--dry-run",
            "--input",
            str(tui_env.lafan_clip),
            "--robot",
            "demo_g1",
            "--output",
            str(out_file),
        ],
    )
    assert dry_res.exit_code == 0
    assert "\x1b[" not in dry_res.output
    assert "Launch Summary" in dry_res.output
    assert "Command Preview" in dry_res.output
    assert "demo_g1" in dry_res.output


# --------------------------------------------------------------------------- non-TTY safety


def test_non_tty_without_dry_run_exits_without_hanging(
    tui_env: TuiTestEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_subprocess(monkeypatch)
    runner = CliRunner()
    result = runner.invoke(tui.app, [])
    assert result.exit_code == 2
    assert "TTY" in result.output
    assert "--dry-run" in result.output
    assert not calls

    class _BlockingPipeStub:
        def isatty(self) -> bool:
            return False

        def read(self, *_args: Any, **_kwargs: Any) -> str:
            raise AssertionError("non-TTY check must never read from a pipe")

        def readline(self, *_args: Any, **_kwargs: Any) -> str:
            raise AssertionError("non-TTY check must never read from a pipe")

    assert tui._can_prompt_interactively(_BlockingPipeStub()) is False  # type: ignore[arg-type]


# --------------------------------------------------------------------------- interactive actions


def test_interactive_run_happy_path_and_exit_code_propagation(
    tui_env: TuiTestEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_subprocess(monkeypatch, returncode=7)
    out_file = tui_env.out_dir / "interactive_out.npz"
    runner = CliRunner()
    stdin = (
        "\n".join(
            [
                str(tui_env.lafan_clip),  # 1: input
                "",  # 2: robot (default demo_g1)
                "",  # 3: calibration (inferred lafan_bvh)
                str(out_file),  # 4: output
                "",  # 5: mode (default auto -> flat)
                "",  # 6: contact (default support)
                "",  # 7: window repair (default False)
                "run",  # action
            ]
        )
        + "\n"
    )

    monkeypatch.setattr(tui, "_can_prompt_interactively", lambda: True)
    result = runner.invoke(tui.app, [], input=stdin)
    assert result.exit_code == 7
    assert len(calls) == 1
    argv = calls[0]["argv"]
    assert calls[0]["kwargs"].get("shell") is False
    assert calls[0]["kwargs"].get("check") is False
    assert argv[:5] == [sys.executable, "-m", "hhtools", "retarget", "run"]
    assert argv[argv.index("--robot") + 1] == "demo_g1"
    assert argv[argv.index("--calibration-reference") + 1] == "lafan_bvh"
    assert argv[argv.index("--backend") + 1] == "frax"
    assert argv[argv.index("--frax-profile") + 1] == "emr"
    assert argv[argv.index("--frax-contact-mode") + 1] == "support"
    assert "--no-window-repair" in argv


def test_interactive_cancel_does_not_execute(
    tui_env: TuiTestEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_subprocess(monkeypatch)
    out_file = tui_env.out_dir / "cancelled.npz"
    runner = CliRunner()
    stdin = (
        "\n".join(
            [
                str(tui_env.lafan_clip),
                "1",
                "",
                str(out_file),
                "flat",
                "off",
                "n",
                "cancel",
            ]
        )
        + "\n"
    )

    monkeypatch.setattr(tui, "_can_prompt_interactively", lambda: True)
    result = runner.invoke(tui.app, [], input=stdin)
    assert result.exit_code == 0
    assert "Cancelled" in result.output
    assert not calls


def test_interactive_revise_updates_options_then_runs(
    tui_env: TuiTestEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_subprocess(monkeypatch, returncode=0)
    out_file = tui_env.out_dir / "revised.npz"
    runner = CliRunner()
    stdin = (
        "\n".join(
            [
                str(tui_env.lafan_clip),
                "demo_g1",
                "",
                str(out_file),
                "flat",
                "support",
                "n",
                "revise",
                "contact",
                "hierarchical",
                "revise",
                "window_repair",
                "y",
                "run",
            ]
        )
        + "\n"
    )

    monkeypatch.setattr(tui, "_can_prompt_interactively", lambda: True)
    result = runner.invoke(tui.app, [], input=stdin)
    assert result.exit_code == 0
    assert len(calls) == 1
    argv = calls[0]["argv"]
    assert argv[argv.index("--frax-contact-mode") + 1] == "hierarchical"
    assert "--window-repair" in argv


def test_interactive_revise_mode_to_scene_downgrades_flat_only_options(
    tui_env: TuiTestEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_subprocess(monkeypatch, returncode=0)
    out_file = tui_env.out_dir / "downgraded.npz"
    runner = CliRunner()
    stdin = (
        "\n".join(
            [
                str(tui_env.lafan_clip),
                "demo_g1",
                "",
                str(out_file),
                "flat",
                "hierarchical",
                "y",
                "revise",
                "mode",
                "scene",
                "run",
            ]
        )
        + "\n"
    )

    monkeypatch.setattr(tui, "_can_prompt_interactively", lambda: True)
    result = runner.invoke(tui.app, [], input=stdin)
    assert result.exit_code == 0
    assert len(calls) == 1
    argv = calls[0]["argv"]
    assert argv[argv.index("--frax-contact-mode") + 1] == "support"
    assert "--no-window-repair" in argv
    assert "--window-repair" not in argv


def test_interactive_overwrite_declined_blocks_execution(
    tui_env: TuiTestEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_subprocess(monkeypatch)
    existing = tui_env.out_dir / "existing.npz"
    existing.write_bytes(b"keep-me")
    runner = CliRunner()
    stdin = (
        "\n".join(
            [
                str(tui_env.lafan_clip),
                "",
                "",
                str(existing),
                "",
                "",
                "",
                "run",
                "",  # default is No
            ]
        )
        + "\n"
    )

    monkeypatch.setattr(tui, "_can_prompt_interactively", lambda: True)
    result = runner.invoke(tui.app, [], input=stdin)
    assert result.exit_code == 1
    assert "Overwrite declined" in result.output
    assert not calls
    assert existing.read_bytes() == b"keep-me"


def test_interactive_overwrite_confirmed_executes(
    tui_env: TuiTestEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_subprocess(monkeypatch, returncode=0)
    existing = tui_env.out_dir / "existing.npz"
    existing.write_bytes(b"old-data")
    runner = CliRunner()
    stdin = (
        "\n".join(
            [
                str(tui_env.lafan_clip),
                "",
                "",
                str(existing),
                "",
                "",
                "",
                "run",
                "y",
            ]
        )
        + "\n"
    )

    monkeypatch.setattr(tui, "_can_prompt_interactively", lambda: True)
    result = runner.invoke(tui.app, [], input=stdin)
    assert result.exit_code == 0
    assert len(calls) == 1
    assert calls[0]["argv"][calls[0]["argv"].index("--output") + 1] == os.path.abspath(
        str(existing)
    )


def test_interactive_scene_mode_rejects_hierarchical_and_recovers(
    tui_env: TuiTestEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_subprocess(monkeypatch)
    out_file = tui_env.out_dir / "scene_out.npz"
    runner = CliRunner()
    stdin = (
        "\n".join(
            [
                str(tui_env.lafan_clip),
                "",
                "",
                str(out_file),
                "scene",
                "hierarchical",  # rejected; re-prompted
                "support",
                # step 7 auto-disabled in scene mode (no prompt)
                "cancel",
            ]
        )
        + "\n"
    )

    monkeypatch.setattr(tui, "_can_prompt_interactively", lambda: True)
    result = runner.invoke(tui.app, [], input=stdin)
    assert result.exit_code == 0
    assert "flat motion only" in result.output
    assert not calls


def test_interactive_eof_fails_cleanly_without_execution(
    tui_env: TuiTestEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_subprocess(monkeypatch)
    runner = CliRunner()
    monkeypatch.setattr(tui, "_can_prompt_interactively", lambda: True)
    result = runner.invoke(tui.app, [], input=f"{tui_env.lafan_clip}\n")
    assert result.exit_code == 2
    assert "Input closed" in result.output
    assert not calls


# Safety and invalid combinations


def test_safety_shell_metacharacters_passed_as_single_argv_no_shell(
    tui_env: TuiTestEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_subprocess(monkeypatch, returncode=0)
    tricky_input = tui_env.root / "motions" / "LAFAN" / "dance; echo pwned.bvh"
    tricky_input.write_text(_LAFAN_BVH_HEADER, encoding="utf-8")
    tricky_out = tui_env.out_dir / "result (1); test.npz"

    runner = CliRunner()
    stdin = (
        "\n".join(
            [
                str(tricky_input),
                "",
                "",
                str(tricky_out),
                "",
                "",
                "",
                "run",
            ]
        )
        + "\n"
    )
    monkeypatch.setattr(tui, "_can_prompt_interactively", lambda: True)
    result = runner.invoke(tui.app, [], input=stdin)
    assert result.exit_code == 0
    assert len(calls) == 1
    assert calls[0]["kwargs"].get("shell") is False
    argv = calls[0]["argv"]
    assert argv[5] == os.path.abspath(str(tricky_input))
    assert argv[argv.index("--output") + 1] == os.path.abspath(str(tricky_out))


@pytest.mark.parametrize(
    ("extra_args", "use_input", "expected_snippet"),
    [
        (["--mode", "scene", "--contact-mode", "hierarchical"], "lafan", "flat motion only"),
        (["--mode", "scene", "--window-repair"], "lafan", "flat FRAX motion only"),
        (["--contact-mode", "hierarchical"], "object_scene", "flat motion only"),
        (["--window-repair"], "terrain_scene", "flat FRAX motion only"),
        (["--mode", "flat"], "object_scene", "scene data"),
        (["--frax-profile", "legacy", "--contact-mode", "support"], "lafan", "--frax-profile emr"),
        (
            ["--frax-profile", "legacy", "--contact-mode", "hierarchical"],
            "lafan",
            "--frax-profile emr",
        ),
        (["--calibration-reference", "bogus_ref"], "lafan", "Unknown calibration reference"),
        (["--limit-frames", "0"], "lafan", "positive integer"),
        (["--human-height", "0.05"], "lafan", "greater than 0.1"),
    ],
)
def test_invalid_flag_combinations_rejected(
    tui_env: TuiTestEnv,
    monkeypatch: pytest.MonkeyPatch,
    extra_args: list[str],
    use_input: str,
    expected_snippet: str,
) -> None:
    calls = _patch_subprocess(monkeypatch)
    input_map = {
        "lafan": tui_env.lafan_clip,
        "object_scene": tui_env.object_scene_npz,
        "terrain_scene": tui_env.terrain_scene_npz,
    }
    runner = CliRunner()
    result = runner.invoke(
        tui.app,
        [
            "--dry-run",
            "--json",
            "--input",
            str(input_map[use_input]),
            "--robot",
            "demo_g1",
            "--output",
            str(tui_env.out_dir / "invalid_out.npz"),
            *extra_args,
        ],
    )
    assert result.exit_code == 2
    error = json.loads(result.stdout)
    assert error["kind"] == "hhtools_tui_error"
    assert error["error"]["code"] == "INVALID_PARAMETER"
    assert expected_snippet in error["error"]["message"]
    assert not calls


def test_invalid_paths_robots_and_json_flag_guards(
    tui_env: TuiTestEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_subprocess(monkeypatch)
    runner = CliRunner()

    # --json requires --dry-run
    json_no_dry = runner.invoke(tui.app, ["--json"])
    assert json_no_dry.exit_code == 2
    assert "--dry-run" in json_no_dry.output

    # --dry-run missing required flags
    missing_flags = runner.invoke(tui.app, ["--dry-run"])
    assert missing_flags.exit_code == 2
    assert "--input" in missing_flags.output

    # Output aliasing input file (direct)
    alias_res = runner.invoke(
        tui.app,
        [
            "--dry-run",
            "--input",
            str(tui_env.plain_npz),
            "--robot",
            "demo_g1",
            "--output",
            str(tui_env.plain_npz),
        ],
    )
    assert alias_res.exit_code == 2
    assert "aliases input" in alias_res.output

    # Output directory overwriting input .npz when --format npz
    dir_alias = runner.invoke(
        tui.app,
        [
            "--dry-run",
            "--input",
            str(tui_env.plain_npz),
            "--robot",
            "demo_g1",
            "--output",
            str(tui_env.plain_npz.parent),
            "--format",
            "npz",
        ],
    )
    assert dir_alias.exit_code == 2
    assert "overwrite input" in dir_alias.output

    # Multi-file directory input with single file output
    multi_out = runner.invoke(
        tui.app,
        [
            "--dry-run",
            "--input",
            str(tui_env.batch_dir),
            "--robot",
            "demo_g1",
            "--output",
            str(tui_env.out_dir / "single.npz"),
        ],
    )
    assert multi_out.exit_code == 2
    assert "directory" in multi_out.output

    # Unknown robot
    unknown_robot = runner.invoke(
        tui.app,
        [
            "--dry-run",
            "--input",
            str(tui_env.lafan_clip),
            "--robot",
            "nonexistent_robot",
            "--output",
            str(tui_env.out_dir / "out.npz"),
        ],
    )
    assert unknown_robot.exit_code == 2
    assert "Unknown robot preset" in unknown_robot.output

    # Robot missing URDF
    no_urdf = runner.invoke(
        tui.app,
        [
            "--dry-run",
            "--input",
            str(tui_env.lafan_clip),
            "--robot",
            "missing_urdf_bot",
            "--output",
            str(tui_env.out_dir / "out.npz"),
        ],
    )
    assert no_urdf.exit_code == 2
    assert "no URDF on disk" in no_urdf.output

    # Unsupported input extension
    bad_ext = tui_env.root / "notes.txt"
    bad_ext.write_text("hello", encoding="utf-8")
    unsupported = runner.invoke(
        tui.app,
        [
            "--dry-run",
            "--input",
            str(bad_ext),
            "--robot",
            "demo_g1",
            "--output",
            str(tui_env.out_dir / "out.npz"),
        ],
    )
    assert unsupported.exit_code == 2
    assert "Unsupported motion file extension" in unsupported.output
    assert not calls


def test_no_ready_robots_refuses_interactive_without_fake_data(
    tui_env: TuiTestEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_subprocess(monkeypatch)
    monkeypatch.setattr(tui, "discover_robots", lambda: [])
    runner = CliRunner()
    monkeypatch.setattr(tui, "_can_prompt_interactively", lambda: True)
    result = runner.invoke(tui.app, [], input=f"{tui_env.lafan_clip}\n")
    assert result.exit_code == 2
    assert "No registered robot presets with a URDF" in result.output
    assert not calls


def test_robot_preset_overrides_tui_defaults(tui_env: TuiTestEnv) -> None:
    path = tui_env.robots_dir / "demo_g1" / "robot.yaml"
    with path.open("a") as stream:
        stream.write("retarget:\n  frax:\n    profile: legacy\n")
    spec = tui.build_launch_spec(
        input_path=tui_env.lafan_clip,
        robot="demo_g1",
        output_path=tui_env.out_dir / "out.npz",
        dry_run=True,
    )
    assert (spec.frax_profile, spec.frax_contact_mode) == ("legacy", "off")
