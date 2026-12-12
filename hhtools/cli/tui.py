"""Interactive Rich TUI launcher for local FRAX/EMR human-to-robot retargeting.

Wraps the real ``hhtools retarget run`` CLI using an explicit ``argv`` list
(``sys.executable -m hhtools retarget run ...``) without invoking a
shell. Supports both step-by-step interactive use on a TTY and non-interactive
``--dry-run`` / ``--dry-run --json`` launch-specification generation.
"""

from __future__ import annotations

import json
import math
import os
import re
import shlex
import subprocess
import sys
import unicodedata
import zipfile
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TextIO, cast

import typer
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from hhtools._version import __version__

if TYPE_CHECKING:
    from hhtools.robot.base import RobotPreset

MotionMode = Literal["auto", "flat", "scene"]
EffectiveMode = Literal["flat", "scene"]
FraxProfile = Literal["emr", "legacy"]
FraxContactMode = Literal["off", "support", "hierarchical"]
OutputFormat = Literal["csv", "npz"]

SUPPORTED_INPUT_EXTENSIONS: tuple[str, ...] = (".npz", ".bvh", ".glb", ".gltf")
MOTION_MODES: tuple[MotionMode, ...] = ("auto", "flat", "scene")
FRAX_PROFILES: tuple[FraxProfile, ...] = ("emr", "legacy")
FRAX_CONTACT_MODES: tuple[FraxContactMode, ...] = ("support", "off", "hierarchical")
OUTPUT_FORMATS: tuple[OutputFormat, ...] = ("csv", "npz")
CALIBRATION_REFERENCES: tuple[str, ...] = (
    "smpl",
    "smplx",
    "gvhmr",
    "soma_bvh",
    "lafan_bvh",
    "mocap_bvh",
    "xsens_mocap",
    "glb",
)

_BRAND = "#62a0ff"
_BRAND_SOFT = "#9fc2ff"
_MUTED = "#8b98ab"
_BORDER = "#34445c"
_WARN = "yellow"
_ERR = "red"
_OK = "green"
_MAX_WIDTH = 104

_UNIFIED_NPZ_REQUIRED_KEYS: frozenset[str] = frozenset(
    {
        "schema_version",
        "name",
        "framerate",
        "up_axis",
        "bone_names",
        "parent_indices",
        "positions",
        "quaternions",
    }
)
_NPZ_OBJECT_REQUIRED_KEYS: frozenset[str] = frozenset(
    {
        "objects_names",
        "objects_positions",
        "objects_quaternions",
        "objects_extents",
    }
)
_MAX_NPZ_METADATA_MEMBER_BYTES = 256 * 1024

_ADAPTER_TO_CALIBRATION: dict[str, tuple[str, str]] = {
    "xsens_mocap": ("xsens_mocap", "inferred from Xsens path"),
    "lafan": ("lafan_bvh", "inferred from LAFAN path"),
    "soma": ("soma_bvh", "inferred from SOMA path"),
    "mocap": ("mocap_bvh", "inferred from mocap path"),
    "gvhmr": ("gvhmr", "inferred from GVHMR path"),
    "motion_x": ("smplx", "inferred from Motion-X/SMPL-X path"),
    "amass": ("smpl", "inferred from AMASS/SMPL path"),
    "glb": ("glb", "inferred from GLB path"),
}

_BVH_DATASET_TO_CALIBRATION: dict[str, tuple[str, str]] = {
    "xsens_mocap": ("xsens_mocap", "inferred from BVH joint names (Xsens)"),
    "lafan": ("lafan_bvh", "inferred from BVH joint names (LAFAN/Mixamo)"),
    "soma": ("soma_bvh", "inferred from BVH joint names (SOMA)"),
    "mocap": ("mocap_bvh", "inferred from BVH joint names (mocap)"),
}

_STEM_TOKEN_TO_CALIBRATION: tuple[tuple[frozenset[str], str, str], ...] = (
    (frozenset({"xsens", "xsensmocap", "100style", "style100"}), "xsens_mocap", "Xsens filename"),
    (frozenset({"lafan", "lafan1", "mixamo"}), "lafan_bvh", "LAFAN filename"),
    (frozenset({"soma"}), "soma_bvh", "SOMA filename"),
    (frozenset({"gvhmr"}), "gvhmr", "GVHMR filename"),
    (frozenset({"smplx", "motionx"}), "smplx", "SMPL-X filename"),
)

_REVISE_FIELD_ALIASES: dict[str, str] = {
    "1": "input",
    "input": "input",
    "motion": "input",
    "2": "robot",
    "robot": "robot",
    "3": "calibration",
    "cal": "calibration",
    "calibration": "calibration",
    "ref": "calibration",
    "4": "output",
    "out": "output",
    "output": "output",
    "5": "mode",
    "mode": "mode",
    "scene": "mode",
    "6": "contact",
    "contact": "contact",
    "contact_mode": "contact",
    "7": "window_repair",
    "window": "window_repair",
    "repair": "window_repair",
    "window_repair": "window_repair",
    "a": "all",
    "all": "all",
    "b": "back",
    "back": "back",
}


class TuiValidationError(ValueError):
    """Raised when TUI launch options or option combinations are invalid."""


@dataclass(frozen=True)
class LaunchSpec:
    """Validated launch specification for ``hhtools retarget run``."""

    schema_version: Literal["1.0"]
    kind: Literal["hhtools_tui_launch"]
    hhtools_version: str
    dry_run: bool
    input_path: str
    input_kind: Literal["file", "directory"]
    input_files: list[str]
    robot: str
    robot_display_name: str
    calibration_reference: str
    calibration_inferred: bool
    calibration_source: str
    calibration_found: bool
    calibration_path: str | None
    output_path: str
    output_kind: Literal["file", "directory"]
    output_format: OutputFormat
    motion_mode: MotionMode
    detected_scene: bool
    effective_mode: EffectiveMode
    backend: Literal["frax"]
    frax_profile: FraxProfile
    frax_contact_mode: FraxContactMode
    window_repair: bool
    limit_frames: int | None
    human_height: float | None
    will_overwrite: bool
    overwrite_targets: list[str]
    warnings: list[str]
    argv: list[str]
    command_preview: str
    ambiguous_overwrite: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dictionary representation."""
        return asdict(self)

    def to_json(self) -> str:
        """Serialize to one strict RFC 8259 JSON line."""
        return json.dumps(
            self.to_dict(),
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )


@dataclass
class _FormDraft:
    """Mutable interactive form state used across initial entry and revisions."""

    input_path: Path
    input_kind: Literal["file", "directory"]
    input_files: list[Path]
    detected_scene: bool
    robot: RobotPreset
    calibration_reference: str
    calibration_inferred: bool
    calibration_source: str
    output_path: Path
    output_format: OutputFormat | None
    motion_mode: MotionMode
    frax_profile: FraxProfile
    frax_contact_mode: FraxContactMode
    window_repair: bool
    limit_frames: int | None
    human_height: float | None

    @property
    def effective_mode(self) -> EffectiveMode:
        if self.motion_mode == "scene" or self.detected_scene:
            return "scene"
        return "flat"


# --------------------------------------------------------------------------- terminal / console


def _no_color_enabled() -> bool:
    """Honor the ``NO_COLOR`` environment variable (any non-empty value)."""
    return bool(os.environ.get("NO_COLOR"))


def _make_console(*, stderr: bool = False) -> Console:
    """Create a Rich console bound to the active stdio stream and ``NO_COLOR``."""
    no_color = _no_color_enabled()
    return Console(
        file=sys.stderr if stderr else sys.stdout,
        no_color=no_color,
        color_system=None if no_color else "auto",
        force_terminal=False if no_color else None,
        highlight=False,
        soft_wrap=False,
    )


def _can_prompt_interactively(stream: TextIO | None = None) -> bool:
    """Never read a pipe, including a pipe with buffered input."""
    target = sys.stdin if stream is None else stream
    try:
        return bool(target and target.isatty())
    except (AttributeError, OSError, ValueError):
        return False


def _emit_error(message: str, *, json_output: bool = False) -> None:
    """Keep application-level validation failures readable by dry-run clients."""
    if json_output:
        typer.echo(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "kind": "hhtools_tui_error",
                    "error": {"code": "INVALID_PARAMETER", "message": message},
                }
            )
        )
        return
    if _no_color_enabled():
        typer.echo(f"Error: {message}", err=True)
        return
    console = _make_console(stderr=True)
    console.print(Text.assemble(("Error: ", f"bold {_ERR}"), (message, "")))


# --------------------------------------------------------------------------- discovery / inference


def discover_robots() -> list[RobotPreset]:
    """Return registered robot presets without mutating files on disk."""
    from hhtools.robot.registry import list_presets_readonly

    return list_presets_readonly()


def _available_calibrations_for_preset(preset: RobotPreset) -> dict[str, Path]:
    """Inspect valid on-disk calibration files for ``preset``."""
    from hhtools.retarget.calibration.calibration import resolve_preset_calibration_file

    found: dict[str, Path] = {}
    if not preset.has_urdf:
        return found
    for ref in CALIBRATION_REFERENCES:
        try:
            cal_path = resolve_preset_calibration_file(preset, ref)
        except (OSError, ValueError):
            continue
        if cal_path is not None:
            found[ref] = cal_path
    return found


@dataclass(frozen=True)
class _NpzProbe:
    """Result of lightweight, pickle-free inspection of an NPZ motion file."""

    has_scene: bool
    motion_name: str | None
    name_uncertain: bool


@dataclass(frozen=True)
class _OutputResolution:
    """Resolved CLI output target, exact overwrites, and collision warnings."""

    output_path: Path
    output_kind: Literal["file", "directory"]
    output_format: OutputFormat
    overwrite_targets: list[str]
    ambiguous_overwrite: bool
    warnings: list[str]


def _npz_member_within_limit(archive: Any, key: str) -> bool:
    """Check expanded NPZ member size before NumPy materializes it."""
    try:
        info = archive.zip.getinfo(f"{key}.npy")
    except (AttributeError, KeyError):
        return False
    return int(info.file_size) <= _MAX_NPZ_METADATA_MEMBER_BYTES


def _read_npz_strings(archive: Any, key: str, *, scalar: bool = False) -> list[str] | None:
    """Read bounded, pickle-free string scalar or 1-D array from an open NPZ archive."""
    import numpy as np

    if key not in archive.files or not _npz_member_within_limit(archive, key):
        return None
    try:
        arr = np.asarray(archive[key])
    except (OSError, ValueError, EOFError, KeyError, TypeError, zipfile.BadZipFile, zlib.error):
        return None
    if arr.dtype.kind not in ("U", "S") or (arr.size != 1 if scalar else arr.ndim != 1):
        return None
    try:
        return [
            raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
            for raw in arr.reshape(-1).tolist()
        ]
    except UnicodeDecodeError:
        return None


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except (OSError, ValueError):
        return False


def _probe_npz(path: Path) -> _NpzProbe:
    """Inspect a motion NPZ pickle-free using ``hhtools.io.npz.load_npz`` rules."""
    import numpy as np

    from hhtools.io.npz import (
        is_terrain_object_entry,
        npz_terrain_sidecar_candidates,
        resolve_npz_mesh_paths,
    )

    try:
        if not zipfile.is_zipfile(path):
            return _NpzProbe(has_scene=False, motion_name=None, name_uncertain=True)
        with np.load(path, allow_pickle=False) as archive:
            keys = set(archive.files)
            schema_vals = _read_npz_strings(archive, "schema_version", scalar=True)
            is_unified = (
                _UNIFIED_NPZ_REQUIRED_KEYS.issubset(keys)
                and schema_vals is not None
                and schema_vals[0] == "1"
            )
            if not is_unified:
                # Non-unified NPZ inputs fall back to AmassAdapter (no scene, uses src.stem).
                # Unrecognized archives carrying a "name" member remain uncertain.
                is_amass = "poses" in keys or {"pose_body", "trans"}.issubset(keys)
                uncertain = "name" in keys and not is_amass
                return _NpzProbe(has_scene=False, motion_name=None, name_uncertain=uncertain)

            name_vals = _read_npz_strings(archive, "name", scalar=True)
            embedded_name = name_vals[0] if name_vals is not None else None
            has_scene = False

            sidecars = (
                npz_terrain_sidecar_candidates(path, embedded_name)
                if embedded_name
                else [path.with_suffix(".pkl")]
            )
            if any(cand != path and _safe_is_file(cand) for cand in sidecars):
                has_scene = True

            if not has_scene and _NPZ_OBJECT_REQUIRED_KEYS.issubset(keys):
                obj_names = _read_npz_strings(archive, "objects_names")
                if obj_names:
                    raw_meshes = (
                        _read_npz_strings(archive, "objects_mesh_paths")
                        if "objects_mesh_paths" in keys
                        else [""] * len(obj_names)
                    )
                    if raw_meshes is not None:
                        meshes = resolve_npz_mesh_paths(raw_meshes, path.parent)
                        first_terrain_seen = False
                        for idx, obj_name in enumerate(obj_names):
                            mesh = meshes[idx] if idx < len(meshes) else ""
                            if is_terrain_object_entry(obj_name, mesh):
                                if not first_terrain_seen:
                                    first_terrain_seen = True
                                    if _safe_is_file(Path(mesh)):
                                        has_scene = True
                                        break
                            else:
                                has_scene = True
                                break

            return _NpzProbe(
                has_scene=has_scene,
                motion_name=embedded_name,
                name_uncertain=name_vals is None,
            )
    except (OSError, ValueError, EOFError, KeyError, TypeError, zipfile.BadZipFile, zlib.error):
        return _NpzProbe(has_scene=False, motion_name=None, name_uncertain=True)


def _detect_file_has_scene(path: Path) -> bool:
    """Lightweight, pickle-free check for terrain or interaction objects."""
    from hhtools.io.mimic_detect import is_omnicontact_capture

    suf = path.suffix.lower()
    if suf == ".bvh":
        return is_omnicontact_capture(path)
    if suf != ".npz":
        return False
    return _probe_npz(path).has_scene


def _detect_input_has_scene(input_path: Path, input_files: Sequence[Path]) -> bool:
    """Return True if the input path or any expanded motion carries scene data."""
    from hhtools.io.mimic_detect import is_omnicontact_capture

    if input_path.is_dir() and is_omnicontact_capture(input_path):
        return True
    return any(_detect_file_has_scene(item) for item in input_files)


def _hint_from_dataset_dirs(candidate_dirs: Sequence[Path]) -> tuple[str, str] | None:
    """Infer a calibration reference from exact dataset directory names."""
    from hhtools.io.dataset_naming import DATASET_DIR_TO_ADAPTER, normalize_dataset_dirname

    for directory in candidate_dirs:
        adapter = DATASET_DIR_TO_ADAPTER.get(normalize_dataset_dirname(directory.name))
        if adapter is not None and adapter in _ADAPTER_TO_CALIBRATION:
            return _ADAPTER_TO_CALIBRATION[adapter]
    return None


def _hint_from_stem(stem: str) -> tuple[str, str] | None:
    """Infer a calibration reference from explicit tokens in a filename stem."""
    tokens = set(re.findall(r"[a-z0-9]+", stem.lower()))
    for match_tokens, ref, label in _STEM_TOKEN_TO_CALIBRATION:
        if tokens & match_tokens:
            return ref, f"inferred from {label}"
    return None


def _hint_from_bvh_header(sample: Path) -> tuple[str, str] | None:
    """Infer a calibration reference from BVH hierarchy joint names."""
    if sample.suffix.lower() != ".bvh" or not sample.is_file():
        return None
    from hhtools.io.bvh_detect import infer_bvh_dataset_from_joints, read_bvh_joint_names

    try:
        joints = read_bvh_joint_names(sample)
    except OSError:
        return None
    if not joints:
        return None
    detected = infer_bvh_dataset_from_joints(joints)
    if detected in _BVH_DATASET_TO_CALIBRATION:
        return _BVH_DATASET_TO_CALIBRATION[detected]
    return None


def infer_calibration_reference(
    input_path: Path,
    input_files: Sequence[Path] | None = None,
) -> tuple[str, str]:
    """Infer a sensible default calibration reference and explanation.

    Prefers BVH joint headers when available, then exact dataset folder hints
    (e.g. ``LAFAN/``, ``Xsens_mocap/``) and filename tokens, before falling back
    to format defaults (``lafan_bvh`` for BVH, ``glb`` for GLB/glTF, ``smpl``
    for NPZ).
    """
    sample = input_files[0] if input_files else input_path
    dir_candidates: list[Path] = [input_path] if input_path.is_dir() else []
    cur = sample.parent
    for _ in range(3):
        if cur == cur.parent:
            break
        dir_candidates.append(cur)
        cur = cur.parent

    hint = (
        _hint_from_bvh_header(sample)
        or _hint_from_dataset_dirs(dir_candidates)
        or _hint_from_stem(sample.stem)
    )
    if hint is not None:
        return hint

    suf = sample.suffix.lower()
    if suf == ".bvh":
        return "lafan_bvh", "default for BVH input"
    if suf in (".glb", ".gltf"):
        return "glb", "inferred from GLB/glTF extension"
    return "smpl", "default for NPZ input"


# --------------------------------------------------------------------------- validation / spec


def _normalize_user_path(raw: str, *, strip_quotes: bool = False) -> Path:
    """Clean and absolutize a user-supplied path without dereferencing symlinks."""
    cleaned = raw.strip()
    if not cleaned:
        raise TuiValidationError("Path cannot be empty.")
    if "\x00" in cleaned:
        raise TuiValidationError("Path must not contain NUL bytes.")
    if (
        strip_quotes
        and len(cleaned) >= 2
        and cleaned[0] == cleaned[-1]
        and cleaned[0] in ("'", '"')
    ):
        unquoted = cleaned[1:-1].strip()
        if unquoted and not Path(cleaned).expanduser().exists():
            cleaned = unquoted
    expanded = Path(cleaned).expanduser()
    return Path(os.path.abspath(str(expanded)))


def _validate_input_path(path: Path) -> tuple[Path, Literal["file", "directory"], list[Path]]:
    """Validate an input motion file or directory for ``hhtools retarget run``."""
    norm = _normalize_user_path(str(path))
    if not norm.exists():
        raise TuiValidationError(f"Input path does not exist: {norm}")
    if norm.is_dir():
        files = sorted(
            child
            for child in norm.iterdir()
            if child.is_file() and child.suffix.lower() in SUPPORTED_INPUT_EXTENSIONS
        )
        if not files:
            exts = ", ".join(SUPPORTED_INPUT_EXTENSIONS)
            raise TuiValidationError(
                f"No supported motion files ({exts}) found in directory: {norm}"
            )
        return norm, "directory", files
    if not norm.is_file():
        raise TuiValidationError(f"Input path must be a regular file or directory: {norm}")
    if norm.suffix.lower() not in SUPPORTED_INPUT_EXTENSIONS:
        exts = ", ".join(SUPPORTED_INPUT_EXTENSIONS)
        raise TuiValidationError(
            f"Unsupported motion file extension {norm.suffix!r}; "
            f"`hhtools retarget run` accepts {exts} files or directories."
        )
    return norm, "file", [norm]


def _resolve_robot_preset(name: str, presets: Sequence[RobotPreset]) -> RobotPreset:
    """Resolve ``name`` to a registered preset with an available URDF."""
    cleaned = name.strip()
    if not cleaned:
        raise TuiValidationError("Robot name cannot be empty.")
    by_name = {preset.name: preset for preset in presets}
    if cleaned not in by_name:
        known = ", ".join(sorted(by_name)) or "<none>"
        raise TuiValidationError(f"Unknown robot preset {cleaned!r}; registered presets: {known}")
    preset = by_name[cleaned]
    if not preset.has_urdf:
        raise TuiValidationError(
            f"Robot preset {preset.name!r} has no URDF on disk ({preset.urdf_path})."
        )
    return preset


def _normalize_choice(value: str, allowed: Sequence[str], label: str) -> str:
    norm = value.strip().lower()
    if norm not in allowed:
        choices = ", ".join(repr(item) for item in allowed)
        raise TuiValidationError(f"{label} must be one of {choices}, got {value!r}")
    return norm


def _resolve_calibration_reference(value: str) -> str:
    """Validate and canonicalize a calibration reference name."""
    from hhtools.retarget.calibration.calibration import normalize_calibration_reference

    cleaned = value.strip().lower()
    if not cleaned:
        raise TuiValidationError("Calibration reference cannot be empty.")
    normalized = normalize_calibration_reference(cleaned)
    if normalized not in CALIBRATION_REFERENCES:
        choices = ", ".join(CALIBRATION_REFERENCES)
        raise TuiValidationError(
            f"Unknown calibration reference {value!r}; expected one of: {choices}"
        )
    return normalized


def _canonical_path_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve(strict=False)))


def _paths_alias(first: Path, second: Path) -> bool:
    """Return True if ``first`` and ``second`` refer to the same file path."""
    if _canonical_path_key(first) == _canonical_path_key(second):
        return True
    try:
        if first.exists() and second.exists() and os.path.samefile(first, second):
            return True
    except OSError:
        return False
    return False


def _stem_key(stem: str) -> str:
    """Case-folded, Unicode-normalized stem key matching CLI collision checks."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", stem).casefold())


def _resolve_output_and_overwrites(
    output: Path,
    input_path: Path,
    input_files: Sequence[Path],
    output_format: str | None,
) -> _OutputResolution:
    """Validate output destination, infer format, and detect exact or ambiguous overwrites."""
    from hhtools.cli.retarget import (
        _collect_protected_input_files,
        _path_aliases_any,
        _resolve_cli_output_path,
    )
    from hhtools.io.export_bundle import _export_path_key, sanitize_export_stem

    norm_out = _normalize_user_path(str(output))
    suf = norm_out.suffix.lower()

    explicit_fmt: OutputFormat | None = None
    if output_format is not None:
        explicit_fmt = cast(
            OutputFormat,
            _normalize_choice(output_format, OUTPUT_FORMATS, "--format"),
        )

    if norm_out.exists() and norm_out.is_dir():
        if suf in (".csv", ".npz"):
            raise TuiValidationError(
                f"Output path {norm_out} exists and is a directory; choose a file path "
                "or a plain output directory."
            )
        output_kind: Literal["file", "directory"] = "directory"
    elif suf in (".csv", ".npz"):
        if len(input_files) != 1:
            raise TuiValidationError(
                "--output is a single file path, but multiple input clips were found; "
                "pass an output directory instead."
            )
        output_kind = "file"
    elif suf:
        raise TuiValidationError(
            f"Unsupported output extension {norm_out.suffix!r}; "
            "use a '.npz' or '.csv' file path, or a directory."
        )
    elif len(input_files) == 1:
        # Matches `hhtools retarget run`: a non-existent single-input path without
        # suffix is treated as a file destination.
        output_kind = "file"
    else:
        output_kind = "directory"

    if explicit_fmt is not None:
        if output_kind == "file" and suf in (".csv", ".npz") and suf[1:] != explicit_fmt:
            raise TuiValidationError(
                f"--format {explicit_fmt!r} conflicts with output suffix {norm_out.suffix!r}."
            )
        resolved_fmt: OutputFormat = explicit_fmt
    elif suf == ".npz":
        resolved_fmt = "npz"
    else:
        resolved_fmt = "csv"

    protected_inputs = list(input_files)
    if input_path.is_file() and input_path not in protected_inputs:
        protected_inputs.append(input_path)
    protected, protected_keys = _collect_protected_input_files(protected_inputs)

    overwrites: list[str] = []
    warnings: list[str] = []
    ambiguous_overwrite = False

    if output_kind == "file":
        norm_out_key = _export_path_key(norm_out)
        for inp in protected:
            if _paths_alias(norm_out, inp) or norm_out_key == _export_path_key(inp):
                raise TuiValidationError(
                    f"Output path {norm_out} aliases input motion file {inp}; "
                    "choose a different destination."
                )
        if norm_out.exists() or norm_out.is_symlink():
            overwrites.append(str(norm_out))
        if overwrites:
            warnings.append(
                f"Execution will overwrite {len(overwrites)} existing output file(s)."
            )
        return _OutputResolution(
            output_path=norm_out,
            output_kind=output_kind,
            output_format=resolved_fmt,
            overwrite_targets=overwrites,
            ambiguous_overwrite=False,
            warnings=warnings,
        )

    # Mirror `hhtools retarget run` (`_resolve_cli_output_path`) for directory outputs.
    used_paths: list[Path] = []
    used_keys: set[str] = set()
    seen_base_keys: set[str] = set()
    duplicate_stems: list[str] = []
    duplicate_stem_keys: set[str] = set()
    uncertain_inputs: list[Path] = []

    for src in input_files:
        raw_stem_cand = norm_out / f"{sanitize_export_stem(src.stem)}.{resolved_fmt}"
        if _path_aliases_any(raw_stem_cand, protected, protected_keys):
            raise TuiValidationError(
                f"Output destination {raw_stem_cand} would overwrite input file {src}; "
                "choose a different output directory."
            )

        raw_motion_name: str | None = None
        if src.suffix.lower() == ".npz":
            probe = _probe_npz(src)
            if probe.name_uncertain:
                uncertain_inputs.append(src)
                continue
            raw_motion_name = probe.motion_name

        base_stem = sanitize_export_stem(raw_motion_name or src.stem)
        base_key = _stem_key(base_stem)
        if base_key in seen_base_keys and base_key not in duplicate_stem_keys:
            duplicate_stem_keys.add(base_key)
            duplicate_stems.append(base_stem)
        seen_base_keys.add(base_key)
        try:
            out_path = _resolve_cli_output_path(
                norm_out,
                src,
                raw_motion_name,
                resolved_fmt,
                output_is_file=False,
                input_paths=protected,
                input_keys=protected_keys,
                used_destinations=used_keys,
                used_paths=used_paths,
            )
        except (typer.BadParameter, IsADirectoryError) as exc:
            raise TuiValidationError(str(exc)) from exc
        if _stem_key(out_path.stem) != base_key and base_key not in duplicate_stem_keys:
            duplicate_stem_keys.add(base_key)
            duplicate_stems.append(base_stem)
        if out_path.exists() or out_path.is_symlink():
            overwrites.append(str(out_path))

    overwrites = sorted(set(overwrites))
    if overwrites:
        warnings.append(
            f"Execution will overwrite {len(overwrites)} existing output file(s)."
        )

    existing_same_ext: list[Path] = []
    if (uncertain_inputs or duplicate_stems) and norm_out.is_dir():
        try:
            existing_same_ext = sorted(
                item
                for item in norm_out.iterdir()
                if item.suffix.lower() == f".{resolved_fmt}" and not item.is_dir()
            )
        except OSError:
            existing_same_ext = []

    if uncertain_inputs and existing_same_ext:
        ambiguous_overwrite = True
        sample = ", ".join(p.name for p in uncertain_inputs[:3])
        if len(uncertain_inputs) > 3:
            sample += ", ..."
        warnings.append(
            f"Ambiguous directory collision: could not determine embedded motion name for "
            f"{sample}; {len(existing_same_ext)} existing .{resolved_fmt} file(s) in "
            f"{norm_out} may be overwritten."
        )

    if duplicate_stems:
        dup_desc = ", ".join(repr(stem) for stem in duplicate_stems[:3])
        if len(duplicate_stems) > 3:
            dup_desc += ", ..."
        overwrite_paths = [Path(item) for item in overwrites]
        extra_matching = [
            item
            for item in existing_same_ext
            if not any(_paths_alias(item, target) for target in overwrite_paths)
            and any(
                _stem_key(item.stem) == dk or _stem_key(item.stem).startswith(f"{dk}_")
                for dk in duplicate_stem_keys
            )
        ]
        if extra_matching:
            ambiguous_overwrite = True
            warnings.append(
                f"Ambiguous directory collision: duplicate export stem(s) ({dup_desc}) "
                f"trigger CLI disambiguation and {len(extra_matching)} matching existing "
                f".{resolved_fmt} file(s) in {norm_out} may be overwritten."
            )
        else:
            warnings.append(
                f"Duplicate export stem(s) ({dup_desc}) detected; `hhtools retarget run` "
                "will disambiguate colliding output filenames."
            )

    return _OutputResolution(
        output_path=norm_out,
        output_kind=output_kind,
        output_format=resolved_fmt,
        overwrite_targets=overwrites,
        ambiguous_overwrite=ambiguous_overwrite,
        warnings=warnings,
    )


def _frax_settings(
    preset: RobotPreset,
    profile: str | None,
    contact: str | None,
    window: bool | None,
    *,
    scene: bool = False,
) -> tuple[FraxProfile, FraxContactMode, bool]:
    """Use the same lightweight robot configuration as preflight and the solver."""
    from hhtools.retarget.frax_backend.config import frax_config_for_preset

    overrides: dict[str, Any] = {}
    if profile is not None:
        overrides["profile"] = _normalize_choice(profile, FRAX_PROFILES, "--frax-profile")
    if contact is not None:
        overrides["contact_mode"] = _normalize_choice(contact, FRAX_CONTACT_MODES, "--contact-mode")
    if window is not None:
        overrides["window_repair"] = window
    try:
        cfg = frax_config_for_preset(preset, scene=scene, **overrides)
    except (TypeError, ValueError) as exc:
        raise TuiValidationError(str(exc)) from exc
    return cfg.profile, cfg.contact_mode, cfg.window_repair


def build_launch_spec(
    *,
    input_path: Path,
    robot: str,
    output_path: Path,
    calibration_reference: str | None = None,
    calibration_inferred: bool | None = None,
    calibration_source: str | None = None,
    motion_mode: str | None = None,
    frax_profile: str | None = None,
    frax_contact_mode: str | None = None,
    window_repair: bool | None = None,
    output_format: str | None = None,
    limit_frames: int | None = None,
    human_height: float | None = None,
    dry_run: bool = False,
    presets: Sequence[RobotPreset] | None = None,
) -> LaunchSpec:
    """Validate every option and assemble a safe, explicit ``LaunchSpec``."""
    from hhtools.retarget.calibration.calibration import resolve_preset_calibration_file

    norm_input, input_kind, input_files = _validate_input_path(input_path)
    available_presets = list(discover_robots() if presets is None else presets)
    preset = _resolve_robot_preset(robot, available_presets)

    detected_scene = _detect_input_has_scene(norm_input, input_files)
    resolved_mode = cast(
        MotionMode,
        _normalize_choice(motion_mode or "auto", MOTION_MODES, "--mode"),
    )
    if resolved_mode == "flat" and detected_scene:
        raise TuiValidationError(
            "Input carries terrain/object scene data and cannot run in 'flat' mode; "
            "use 'scene' or 'auto'."
        )
    effective_mode: EffectiveMode = (
        "scene" if resolved_mode == "scene" or detected_scene else "flat"
    )

    resolved_profile, resolved_contact, resolved_window_repair = _frax_settings(
        preset, frax_profile, frax_contact_mode, window_repair, scene=effective_mode == "scene"
    )
    if resolved_contact == "hierarchical" and effective_mode == "scene":
        raise TuiValidationError(
            "Contact mode 'hierarchical' is available for flat motion only; "
            "choose 'support' or 'off' for scene motion."
        )

    if resolved_window_repair and effective_mode == "scene":
        raise TuiValidationError("--window-repair is supported for flat FRAX motion only.")

    if limit_frames is not None and (isinstance(limit_frames, bool) or limit_frames <= 0):
        raise TuiValidationError("--limit-frames must be a positive integer.")
    if human_height is not None and (
        isinstance(human_height, bool) or not math.isfinite(human_height) or human_height <= 0.1
    ):
        raise TuiValidationError("--human-height must be a finite number greater than 0.1 metres.")

    if calibration_reference is None:
        inferred_ref, inferred_reason = infer_calibration_reference(norm_input, input_files)
        resolved_cal_ref = inferred_ref
        cal_inferred = True
        cal_source = inferred_reason
    else:
        resolved_cal_ref = _resolve_calibration_reference(calibration_reference)
        cal_inferred = False if calibration_inferred is None else calibration_inferred
        cal_source = calibration_source or "explicit"

    warnings: list[str] = []
    cal_path: Path | None = None
    try:
        cal_path = resolve_preset_calibration_file(preset, resolved_cal_ref)
    except ValueError as err:
        warnings.append(f"Saved calibration could not be loaded cleanly: {err}")
    if cal_path is None:
        warnings.append(
            f"No saved calibration found for robot {preset.name!r} with reference "
            f"{resolved_cal_ref!r}; run `hhtools robot calibrate {preset.name} "
            f"-r {resolved_cal_ref}` before executing."
        )

    out_res = _resolve_output_and_overwrites(
        output_path,
        norm_input,
        input_files,
        output_format,
    )
    warnings.extend(out_res.warnings)

    argv: list[str] = [
        sys.executable,
        "-m",
        "hhtools",
        "retarget",
        "run",
        str(norm_input),
        "--robot",
        preset.name,
        "--output",
        str(out_res.output_path),
        "--calibration-reference",
        resolved_cal_ref,
        "--backend",
        "frax",
        "--frax-profile",
        resolved_profile,
        "--frax-contact-mode",
        resolved_contact,
        "--window-repair" if resolved_window_repair else "--no-window-repair",
    ]
    if output_format is not None:
        argv.extend(["--format", out_res.output_format])
    if limit_frames is not None:
        argv.extend(["--limit-frames", str(limit_frames)])
    if human_height is not None:
        argv.extend(["--human-height", f"{human_height:g}"])

    return LaunchSpec(
        schema_version="1.0",
        kind="hhtools_tui_launch",
        hhtools_version=__version__,
        dry_run=dry_run,
        input_path=str(norm_input),
        input_kind=input_kind,
        input_files=[str(item) for item in input_files],
        robot=preset.name,
        robot_display_name=preset.display_name,
        calibration_reference=resolved_cal_ref,
        calibration_inferred=cal_inferred,
        calibration_source=cal_source,
        calibration_found=cal_path is not None,
        calibration_path=str(cal_path) if cal_path is not None else None,
        output_path=str(out_res.output_path),
        output_kind=out_res.output_kind,
        output_format=out_res.output_format,
        motion_mode=resolved_mode,
        detected_scene=detected_scene,
        effective_mode=effective_mode,
        backend="frax",
        frax_profile=resolved_profile,
        frax_contact_mode=resolved_contact,
        window_repair=resolved_window_repair,
        limit_frames=limit_frames,
        human_height=human_height,
        will_overwrite=bool(out_res.overwrite_targets),
        overwrite_targets=out_res.overwrite_targets,
        warnings=warnings,
        argv=argv,
        command_preview=shlex.join(argv),
        ambiguous_overwrite=out_res.ambiguous_overwrite,
    )


def execute_launch_spec(spec: LaunchSpec) -> int:
    """Execute ``spec.argv`` directly with no shell and return the child exit status."""
    completed = subprocess.run(list(spec.argv), check=False, shell=False)
    return int(completed.returncode)


# --------------------------------------------------------------------------- Rich rendering


def _panel_width(console: Console) -> int:
    return min(console.width, _MAX_WIDTH)


def _render_banner(console: Console) -> None:
    title = Text.assemble(
        ("HHTOOLS TUI", "bold"),
        (f"   v{__version__}", _MUTED),
    )
    subtitle = Text(
        "Step-by-step local FRAX/EMR human-to-robot retarget launcher (hhtools retarget run).",
        style=_MUTED,
    )
    hint = Text(
        "Press Enter to accept [default]. Review the command preview before running.",
        style=_BRAND_SOFT,
    )
    console.print(
        Panel(
            Group(title, subtitle, hint),
            border_style=_BORDER,
            padding=(0, 2),
            width=_panel_width(console),
        )
    )


def _render_robot_table(
    console: Console,
    presets: Sequence[RobotPreset],
    cal_map: Mapping[str, dict[str, Path]],
) -> None:
    table = Table(
        title="Registered robots",
        border_style=_BORDER,
        show_header=True,
        width=_panel_width(console),
    )
    table.add_column("#", justify="right", style=_MUTED, no_wrap=True)
    table.add_column("Name", style="bold")
    table.add_column("Display", style=_MUTED)
    table.add_column("Status", no_wrap=True)
    table.add_column("Saved calibrations")

    for idx, preset in enumerate(presets, start=1):
        status = Text("ready", style=_OK) if preset.has_urdf else Text("missing URDF", style=_WARN)
        cals = sorted(cal_map.get(preset.name, ()))
        cal_text = Text(", ".join(cals) if cals else "none", style="" if cals else _MUTED)
        table.add_row(str(idx), preset.name, preset.display_name, status, cal_text)
    console.print(table)


def render_launch_summary(console: Console, spec: LaunchSpec) -> None:
    """Render the Rich configuration summary and exact command preview."""
    width = _panel_width(console)
    table = Table.grid(expand=True, padding=(0, 2))
    table.add_column(width=20, style="bold")
    table.add_column(ratio=1)

    clip_count = len(spec.input_files)
    clip_label = "clip" if clip_count == 1 else "clips"
    scene_tag = "scene detected" if spec.detected_scene else "flat"
    input_detail = f"{spec.input_path}  ({clip_count} {clip_label}, {scene_tag})"
    table.add_row("Input motion", Text(input_detail))
    table.add_row(
        "Robot",
        Text(
            f"{spec.robot} ({spec.robot_display_name})"
            if spec.robot_display_name != spec.robot
            else spec.robot
        ),
    )

    cal_status = "saved" if spec.calibration_found else "not found on disk"
    cal_style = _OK if spec.calibration_found else _WARN
    table.add_row(
        "Calibration ref",
        Text.assemble(
            (spec.calibration_reference, "bold"),
            (f"  [{spec.calibration_source}; ", _MUTED),
            (cal_status, cal_style),
            ("]", _MUTED),
        ),
    )

    out_parts: list[tuple[str, str]] = [
        (spec.output_path, ""),
        (f"  ({spec.output_kind}, {spec.output_format.upper()})", _MUTED),
    ]
    if spec.will_overwrite:
        out_parts.append(("  [OVERWRITE]", f"bold {_WARN}"))
    elif spec.ambiguous_overwrite:
        out_parts.append(("  [POSSIBLE OVERWRITE]", f"bold {_WARN}"))
    table.add_row("Output", Text.assemble(*out_parts))

    mode_desc = (
        f"{spec.motion_mode} -> {spec.effective_mode}"
        if spec.motion_mode == "auto"
        else spec.motion_mode
    )
    table.add_row("Motion mode", Text(mode_desc))
    table.add_row(
        "Solver",
        Text(
            f"backend={spec.backend}, profile={spec.frax_profile}, "
            f"contact={spec.frax_contact_mode}, "
            f"window_repair={'on' if spec.window_repair else 'off'}"
        ),
    )
    if spec.limit_frames is not None:
        table.add_row("Frame limit", Text(str(spec.limit_frames)))
    if spec.human_height is not None:
        table.add_row("Human height", Text(f"{spec.human_height:g} m"))

    summary_title = "Launch Summary (Dry Run)" if spec.dry_run else "Launch Summary"
    console.print(
        Panel(
            table,
            title=summary_title,
            border_style=_BRAND,
            padding=(0, 1),
            width=width,
        )
    )

    preview_body = Group(
        Text(spec.command_preview, style=_BRAND_SOFT),
        Text("Direct argv execution (no shell).", style=_MUTED),
    )
    console.print(
        Panel(
            preview_body,
            title="Command Preview",
            border_style=_BORDER,
            padding=(0, 1),
            width=width,
        )
    )

    if spec.warnings:
        warn_lines = [Text.assemble(("• ", _WARN), (item, "")) for item in spec.warnings]
        console.print(
            Panel(
                Group(*warn_lines),
                title="Warnings",
                border_style=_WARN,
                padding=(0, 1),
                width=width,
            )
        )


# --------------------------------------------------------------------------- interactive prompts


def _step_heading(console: Console, step: int, total: int, title: str) -> None:
    console.print()
    console.print(Text.assemble((f"[{step}/{total}] ", f"bold {_BRAND}"), (title, "bold")))


def _ask_line(console: Console, label: str, *, default: str | None = None) -> str:
    parts: list[tuple[str, str]] = [(label, f"bold {_BRAND}")]
    if default is not None:
        parts.append((" [", _MUTED))
        parts.append((default, _BRAND_SOFT))
        parts.append(("]", _MUTED))
    parts.append((": ", f"bold {_BRAND}"))
    raw = console.input(Text.assemble(*parts)).strip()
    if not raw and default is not None:
        return default
    return raw


def _ask_choice(
    console: Console,
    label: str,
    choices: Sequence[str],
    *,
    default: str,
    aliases: Mapping[str, str] | None = None,
    rejected_reasons: Mapping[str, str] | None = None,
) -> str:
    while True:
        raw = _ask_line(console, f"{label} ({'/'.join(choices)})", default=default)
        norm = raw.strip().lower()
        if aliases and norm in aliases:
            norm = aliases[norm]
        if rejected_reasons and norm in rejected_reasons:
            console.print(Text(rejected_reasons[norm], style=_ERR))
            continue
        if norm in choices:
            return norm
        console.print(
            Text(
                f"Invalid choice {raw!r}. Choose one of: {', '.join(choices)}.",
                style=_ERR,
            )
        )


def _ask_yes_no(console: Console, label: str, *, default: bool = False) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        raw = _ask_line(console, f"{label} [{hint}]", default=None)
        if not raw:
            return default
        norm = raw.strip().lower()
        if norm in ("y", "yes", "true", "1"):
            return True
        if norm in ("n", "no", "false", "0"):
            return False
        console.print(Text("Please enter 'y' or 'n'.", style=_ERR))


def _default_output_path(
    input_path: Path,
    input_kind: Literal["file", "directory"],
    robot_name: str,
) -> Path:
    from hhtools.io.export_bundle import sanitize_export_stem

    safe_robot = sanitize_export_stem(robot_name)
    if input_kind == "file":
        safe_stem = sanitize_export_stem(input_path.stem)
        return input_path.parent / f"{safe_stem}_{safe_robot}.npz"
    safe_dir = sanitize_export_stem(input_path.name)
    return input_path.parent / f"{safe_dir}_{safe_robot}_retargeted"


def _prompt_input(
    console: Console,
    *,
    default: Path | None = None,
) -> tuple[Path, Literal["file", "directory"], list[Path], bool]:
    default_str = str(default) if default is not None else None
    while True:
        raw = _ask_line(
            console,
            "Input motion (.npz, .bvh, .glb, .gltf, or directory)",
            default=default_str,
        )
        try:
            candidate = _normalize_user_path(raw, strip_quotes=True)
            norm_input, kind, files = _validate_input_path(candidate)
        except TuiValidationError as err:
            console.print(Text(str(err), style=_ERR))
            continue
        has_scene = _detect_input_has_scene(norm_input, files)
        scene_note = "scene detected" if has_scene else "flat"
        console.print(
            Text(
                f"  Found {len(files)} motion file(s) ({scene_note}).",
                style=_MUTED,
            )
        )
        return norm_input, kind, files, has_scene


def _prompt_robot(
    console: Console,
    presets: Sequence[RobotPreset],
    cal_map: Mapping[str, dict[str, Path]],
    *,
    default_name: str | None = None,
) -> RobotPreset:
    _render_robot_table(console, presets, cal_map)
    ready = [preset for preset in presets if preset.has_urdf]
    resolved_default = default_name
    if resolved_default is None or not any(p.name == resolved_default for p in ready):
        resolved_default = ready[0].name

    while True:
        raw = _ask_line(console, "Robot (number or name)", default=resolved_default)
        selected_name = raw
        if raw.isdigit():
            idx = int(raw)
            if 1 <= idx <= len(presets):
                selected_name = presets[idx - 1].name
            else:
                console.print(
                    Text(
                        f"Robot number must be between 1 and {len(presets)}.",
                        style=_ERR,
                    )
                )
                continue
        try:
            return _resolve_robot_preset(selected_name, presets)
        except TuiValidationError as err:
            console.print(Text(str(err), style=_ERR))


def _prompt_calibration(
    console: Console,
    input_path: Path,
    input_files: Sequence[Path],
    robot: RobotPreset,
    cal_map: Mapping[str, dict[str, Path]],
    *,
    explicit_default: str | None = None,
) -> tuple[str, bool, str]:
    inferred_ref, inferred_reason = infer_calibration_reference(input_path, input_files)
    saved_refs = sorted(cal_map.get(robot.name, ()))
    saved_desc = ", ".join(saved_refs) if saved_refs else "none"
    console.print(
        Text(
            f"  Suggested: {inferred_ref} ({inferred_reason}) | saved for {robot.name}: "
            f"{saved_desc}",
            style=_MUTED,
        )
    )
    console.print(Text(f"  Choices: {', '.join(CALIBRATION_REFERENCES)}", style=_MUTED))

    default_ref = explicit_default or inferred_ref
    while True:
        raw = _ask_line(console, "Calibration reference", default=default_ref)
        try:
            resolved = _resolve_calibration_reference(raw)
        except TuiValidationError as err:
            console.print(Text(str(err), style=_ERR))
            continue
        if explicit_default is None and resolved == inferred_ref:
            return resolved, True, inferred_reason
        return resolved, False, "explicit"


def _prompt_output(
    console: Console,
    input_path: Path,
    input_kind: Literal["file", "directory"],
    input_files: Sequence[Path],
    robot_name: str,
    output_format: OutputFormat | None,
    *,
    default: Path | None = None,
) -> Path:
    suggested = default or _default_output_path(input_path, input_kind, robot_name)
    while True:
        raw = _ask_line(
            console,
            "Output path (.npz, .csv, or directory)",
            default=str(suggested),
        )
        try:
            candidate = _normalize_user_path(raw, strip_quotes=True)
            resolved = _resolve_output_and_overwrites(
                candidate,
                input_path,
                input_files,
                output_format,
            )
        except TuiValidationError as err:
            console.print(Text(str(err), style=_ERR))
            continue
        if resolved.overwrite_targets:
            console.print(
                Text(
                    f"  Note: {len(resolved.overwrite_targets)} existing file(s) will require "
                    "overwrite confirmation before execution.",
                    style=_WARN,
                )
            )
        if resolved.ambiguous_overwrite:
            console.print(
                Text(
                    "  Note: ambiguous directory collision detected; overwrite confirmation "
                    "will be required before execution.",
                    style=_WARN,
                )
            )
        return resolved.output_path


def _prompt_motion_mode(
    console: Console,
    *,
    detected_scene: bool,
    default: MotionMode | None = None,
) -> MotionMode:
    if detected_scene:
        console.print(
            Text(
                "  Scene data detected on input; flat-only options are unavailable.",
                style=_MUTED,
            )
        )
        chosen_default: MotionMode = "scene" if default in (None, "flat") else default
        return cast(
            MotionMode,
            _ask_choice(
                console,
                "Motion mode",
                ("scene", "auto"),
                default=chosen_default,
                rejected_reasons={
                    "flat": (
                        "Input carries terrain/object scene data and cannot use 'flat' mode; "
                        "choose 'scene' or 'auto'."
                    )
                },
            ),
        )

    console.print(
        Text(
            "  auto = detect per clip | flat = flat floor (enables hierarchical & window repair) "
            "| scene = terrain/objects",
            style=_MUTED,
        )
    )
    return cast(
        MotionMode,
        _ask_choice(
            console,
            "Motion mode",
            MOTION_MODES,
            default=default or "auto",
        ),
    )


def _prompt_contact_mode(
    console: Console,
    *,
    effective_mode: EffectiveMode,
    frax_profile: FraxProfile,
    default: FraxContactMode | None = None,
) -> FraxContactMode:
    if frax_profile == "legacy":
        console.print(Text("  Contact mode fixed to 'off' by --frax-profile legacy.", style=_MUTED))
        return "off"

    if effective_mode == "scene":
        chosen_default: FraxContactMode = default if default in ("support", "off") else "support"
        console.print(
            Text(
                "  Scene mode supports 'support' (default) or 'off' (hierarchical is flat-only).",
                style=_MUTED,
            )
        )
        return cast(
            FraxContactMode,
            _ask_choice(
                console,
                "FRAX contact mode",
                ("support", "off"),
                default=chosen_default,
                rejected_reasons={
                    "hierarchical": (
                        "Contact mode 'hierarchical' is available for flat motion only; "
                        "choose 'support' or 'off'."
                    )
                },
            ),
        )

    return cast(
        FraxContactMode,
        _ask_choice(
            console,
            "FRAX contact mode",
            FRAX_CONTACT_MODES,
            default=default or "support",
        ),
    )


def _prompt_window_repair(
    console: Console,
    *,
    effective_mode: EffectiveMode,
    default: bool = False,
) -> bool:
    if effective_mode == "scene":
        console.print(Text("  Window repair disabled (flat FRAX only).", style=_MUTED))
        return False
    return _ask_yes_no(
        console,
        "Enable flat FRAX window repair (21-frame SQP)",
        default=default,
    )


def _reconcile_draft_after_mode_change(console: Console, draft: _FormDraft) -> None:
    """Keep contact mode and window repair valid after a mode or input change."""
    if draft.effective_mode == "scene":
        if draft.frax_contact_mode == "hierarchical":
            draft.frax_contact_mode = "support" if draft.frax_profile == "emr" else "off"
            console.print(
                Text(
                    f"  Adjusted contact mode to {draft.frax_contact_mode!r} "
                    "(hierarchical is flat-only).",
                    style=_WARN,
                )
            )
        if draft.window_repair:
            draft.window_repair = False
            console.print(
                Text(
                    "  Disabled window repair (flat FRAX only).",
                    style=_WARN,
                )
            )


def _reconcile_draft_after_input_change(
    console: Console,
    draft: _FormDraft,
) -> None:
    """Refresh dependent draft fields after the input motion path changes."""
    if draft.detected_scene and draft.motion_mode == "flat":
        draft.motion_mode = "scene"
        console.print(
            Text(
                "  Switched motion mode from 'flat' to 'scene' because the new input has scene "
                "data.",
                style=_WARN,
            )
        )
    _reconcile_draft_after_mode_change(console, draft)

    if draft.calibration_inferred:
        ref, reason = infer_calibration_reference(draft.input_path, draft.input_files)
        draft.calibration_reference = ref
        draft.calibration_source = reason
        console.print(
            Text(
                f"  Updated inferred calibration reference to {ref!r} ({reason}).",
                style=_MUTED,
            )
        )

    try:
        _resolve_output_and_overwrites(
            draft.output_path,
            draft.input_path,
            draft.input_files,
            draft.output_format,
        )
    except TuiValidationError as err:
        console.print(Text(f"  Current output is no longer valid: {err}", style=_WARN))
        draft.output_path = _prompt_output(
            console,
            draft.input_path,
            draft.input_kind,
            draft.input_files,
            draft.robot.name,
            draft.output_format,
            default=None,
        )


def _run_revise(
    console: Console,
    draft: _FormDraft,
    presets: Sequence[RobotPreset],
    cal_map: Mapping[str, dict[str, Path]],
    pinned: tuple[FraxProfile | None, FraxContactMode | None, bool | None],
) -> None:
    """Allow revising one or all fields from the review menu."""
    console.print(
        Text(
            "Revise: 1) input  2) robot  3) calibration  4) output  "
            "5) mode  6) contact  7) window_repair  a) all  b) back",
            style=_MUTED,
        )
    )
    field_choice = _ask_choice(
        console,
        "Field to revise",
        (
            "input",
            "robot",
            "calibration",
            "output",
            "mode",
            "contact",
            "window_repair",
            "all",
            "back",
        ),
        default="back",
        aliases=_REVISE_FIELD_ALIASES,
    )
    if field_choice == "back":
        return

    fields_to_edit = (
        ("input", "robot", "calibration", "output", "mode", "contact", "window_repair")
        if field_choice == "all"
        else (field_choice,)
    )
    for item in fields_to_edit:
        if item == "input":
            inp, kind, files, has_scene = _prompt_input(console, default=draft.input_path)
            draft.input_path = inp
            draft.input_kind = kind
            draft.input_files = files
            draft.detected_scene = has_scene
            _reconcile_draft_after_input_change(console, draft)
        elif item == "robot":
            selected = _prompt_robot(console, presets, cal_map, default_name=draft.robot.name)
            if selected.name != draft.robot.name:
                draft.robot = selected
                draft.frax_profile, draft.frax_contact_mode, draft.window_repair = _frax_settings(
                    selected, *pinned
                )
                _reconcile_draft_after_input_change(console, draft)
        elif item == "calibration":
            ref, inferred, source = _prompt_calibration(
                console,
                draft.input_path,
                draft.input_files,
                draft.robot,
                cal_map,
                explicit_default=None
                if draft.calibration_inferred
                else draft.calibration_reference,
            )
            draft.calibration_reference = ref
            draft.calibration_inferred = inferred
            draft.calibration_source = source
        elif item == "output":
            draft.output_path = _prompt_output(
                console,
                draft.input_path,
                draft.input_kind,
                draft.input_files,
                draft.robot.name,
                draft.output_format,
                default=draft.output_path,
            )
        elif item == "mode":
            draft.motion_mode = _prompt_motion_mode(
                console,
                detected_scene=draft.detected_scene,
                default=draft.motion_mode,
            )
            _reconcile_draft_after_mode_change(console, draft)
        elif item == "contact":
            draft.frax_contact_mode = _prompt_contact_mode(
                console,
                effective_mode=draft.effective_mode,
                frax_profile=draft.frax_profile,
                default=draft.frax_contact_mode,
            )
        elif item == "window_repair":
            draft.window_repair = _prompt_window_repair(
                console,
                effective_mode=draft.effective_mode,
                default=draft.window_repair,
            )


def _run_interactive(
    console: Console,
    *,
    presets: Sequence[RobotPreset],
    input_path: Path | None,
    robot: str | None,
    calibration_reference: str | None,
    output_path: Path | None,
    motion_mode: MotionMode | None,
    frax_profile: FraxProfile | None,
    frax_contact_mode: FraxContactMode | None,
    window_repair: bool | None,
    output_format: OutputFormat | None,
    limit_frames: int | None,
    human_height: float | None,
) -> int:
    """Run the 7-step interactive launcher, summary review, and execution."""
    ready_presets = [preset for preset in presets if preset.has_urdf]
    if not ready_presets:
        raise TuiValidationError(
            "No registered robot presets with a URDF were found. "
            "Run `hhtools robot list` or `hhtools robot add` first."
        )

    cal_map = {preset.name: _available_calibrations_for_preset(preset) for preset in presets}
    _render_banner(console)

    _step_heading(console, 1, 7, "Input motion")
    norm_input, input_kind, input_files, detected_scene = _prompt_input(
        console,
        default=input_path,
    )

    _step_heading(console, 2, 7, "Registered robot")
    selected_robot = _prompt_robot(console, presets, cal_map, default_name=robot)

    _step_heading(console, 3, 7, "Calibration reference")
    cal_ref, cal_inferred, cal_source = _prompt_calibration(
        console,
        norm_input,
        input_files,
        selected_robot,
        cal_map,
        explicit_default=calibration_reference,
    )

    _step_heading(console, 4, 7, "Output destination")
    norm_out = _prompt_output(
        console,
        norm_input,
        input_kind,
        input_files,
        selected_robot.name,
        output_format,
        default=output_path,
    )

    _step_heading(console, 5, 7, "Motion mode")
    selected_mode = _prompt_motion_mode(
        console,
        detected_scene=detected_scene,
        default=motion_mode,
    )
    effective: EffectiveMode = "scene" if selected_mode == "scene" or detected_scene else "flat"

    pinned = (frax_profile, frax_contact_mode, window_repair)
    frax_profile, frax_contact_mode, window_repair = _frax_settings(selected_robot, *pinned)
    _step_heading(console, 6, 7, "FRAX contact mode")
    selected_contact = _prompt_contact_mode(
        console,
        effective_mode=effective,
        frax_profile=frax_profile,
        default=frax_contact_mode,
    )

    _step_heading(console, 7, 7, "Optional window repair")
    selected_window_repair = _prompt_window_repair(
        console,
        effective_mode=effective,
        default=window_repair,
    )

    draft = _FormDraft(
        input_path=norm_input,
        input_kind=input_kind,
        input_files=input_files,
        detected_scene=detected_scene,
        robot=selected_robot,
        calibration_reference=cal_ref,
        calibration_inferred=cal_inferred,
        calibration_source=cal_source,
        output_path=norm_out,
        output_format=output_format,
        motion_mode=selected_mode,
        frax_profile=frax_profile,
        frax_contact_mode=selected_contact,
        window_repair=selected_window_repair,
        limit_frames=limit_frames,
        human_height=human_height,
    )

    while True:
        spec = build_launch_spec(
            input_path=draft.input_path,
            robot=draft.robot.name,
            output_path=draft.output_path,
            calibration_reference=draft.calibration_reference,
            calibration_inferred=draft.calibration_inferred,
            calibration_source=draft.calibration_source,
            motion_mode=draft.motion_mode,
            frax_profile=draft.frax_profile,
            frax_contact_mode=draft.frax_contact_mode,
            window_repair=draft.window_repair,
            output_format=draft.output_format,
            limit_frames=draft.limit_frames,
            human_height=draft.human_height,
            dry_run=False,
            presets=presets,
        )
        console.print()
        render_launch_summary(console, spec)

        action = _ask_choice(
            console,
            "Action",
            ("run", "revise", "cancel"),
            default="run",
            aliases={
                "r": "run",
                "e": "revise",
                "edit": "revise",
                "c": "cancel",
                "q": "cancel",
                "quit": "cancel",
            },
        )
        if action == "cancel":
            console.print(Text("Cancelled. No command was executed.", style=_MUTED))
            return 0
        if action == "revise":
            _run_revise(console, draft, presets, cal_map, pinned)
            continue

        if spec.will_overwrite or spec.ambiguous_overwrite:
            if spec.will_overwrite:
                console.print(
                    Text("Existing output file(s) will be overwritten:", style=f"bold {_WARN}")
                )
                for target in spec.overwrite_targets:
                    console.print(Text(f"  - {target}", style=_WARN))
            if spec.ambiguous_overwrite:
                console.print(
                    Text(
                        "Output directory may have an ambiguous filename collision:",
                        style=f"bold {_WARN}",
                    )
                )
                for item in spec.warnings:
                    if item.startswith("Ambiguous directory collision:"):
                        console.print(Text(f"  - {item}", style=_WARN))
            prompt_label = (
                "Confirm overwrite before execution"
                if spec.will_overwrite
                else "Confirm possible directory overwrite before execution"
            )
            if not _ask_yes_no(console, prompt_label, default=False):
                console.print(Text("Overwrite declined. No command was executed.", style=_WARN))
                return 1

        console.print(Text("Launching `hhtools retarget run`...", style=_BRAND_SOFT))
        return execute_launch_spec(spec)


# --------------------------------------------------------------------------- Typer app


app = typer.Typer(
    help=(
        "Interactive Rich TUI for local FRAX/EMR human-to-robot retargeting "
        "(wraps `hhtools retarget run`)."
    ),
    no_args_is_help=False,
    add_completion=False,
    pretty_exceptions_show_locals=False,
)


def _validate_pre_flags(
    *,
    mode: str | None,
    contact_mode: str | None,
    frax_profile: str | None,
    window_repair: bool | None,
    output_format: str | None,
    calibration_reference: str | None,
    limit_frames: int | None,
    human_height: float | None,
) -> tuple[
    MotionMode | None,
    FraxContactMode | None,
    FraxProfile | None,
    OutputFormat | None,
    str | None,
]:
    """Pre-validate explicit CLI options before prompting or building a spec."""
    resolved_profile = (
        cast(FraxProfile, _normalize_choice(frax_profile, FRAX_PROFILES, "--frax-profile"))
        if frax_profile is not None
        else None
    )
    resolved_mode = (
        cast(MotionMode, _normalize_choice(mode, MOTION_MODES, "--mode"))
        if mode is not None
        else None
    )
    resolved_contact = (
        cast(
            FraxContactMode,
            _normalize_choice(contact_mode, FRAX_CONTACT_MODES, "--contact-mode"),
        )
        if contact_mode is not None
        else None
    )
    if resolved_profile == "legacy" and resolved_contact is not None and resolved_contact != "off":
        raise TuiValidationError(
            f"Contact mode {resolved_contact!r} requires --frax-profile emr "
            "(explicit 'legacy' profile resolves contact mode to 'off')."
        )
    if resolved_mode == "scene" and resolved_contact == "hierarchical":
        raise TuiValidationError(
            "Contact mode 'hierarchical' is available for flat motion only; "
            "choose 'support' or 'off' for scene motion."
        )
    if resolved_mode == "scene" and window_repair is True:
        raise TuiValidationError("--window-repair is supported for flat FRAX motion only.")
    resolved_fmt = (
        cast(OutputFormat, _normalize_choice(output_format, OUTPUT_FORMATS, "--format"))
        if output_format is not None
        else None
    )
    resolved_cal = (
        _resolve_calibration_reference(calibration_reference)
        if calibration_reference is not None
        else None
    )
    if limit_frames is not None and (isinstance(limit_frames, bool) or limit_frames <= 0):
        raise TuiValidationError("--limit-frames must be a positive integer.")
    if human_height is not None and (
        isinstance(human_height, bool) or not math.isfinite(human_height) or human_height <= 0.1
    ):
        raise TuiValidationError("--human-height must be a finite number greater than 0.1 metres.")
    return resolved_mode, resolved_contact, resolved_profile, resolved_fmt, resolved_cal


@app.callback(invoke_without_command=True)
def tui(
    ctx: typer.Context,
    input_path: Path | None = typer.Option(
        None,
        "--input",
        "-i",
        help="Input motion file (.npz, .bvh, .glb, .gltf) or directory.",
    ),
    robot: str | None = typer.Option(
        None,
        "--robot",
        "-r",
        help="Registered robot preset name (see `hhtools robot list`).",
    ),
    calibration_reference: str | None = typer.Option(
        None,
        "--calibration-reference",
        "--cal-ref",
        help=(
            "Calibration reference (smpl, smplx, gvhmr, soma_bvh, lafan_bvh, "
            "mocap_bvh, xsens_mocap, glb). Inferred from input when omitted."
        ),
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Output .npz/.csv file or output directory.",
    ),
    mode: str | None = typer.Option(
        None,
        "--mode",
        "--scene-mode",
        help=(
            "Validate options for auto, flat or scene motion. The solver detects "
            "terrain and objects per clip. This flag does not add a scene."
        ),
    ),
    contact_mode: str | None = typer.Option(
        None,
        "--contact-mode",
        "--frax-contact-mode",
        help=(
            "FRAX foot contact mode: 'support' (default for emr), 'off', or "
            "'hierarchical' (flat motion only)."
        ),
    ),
    frax_profile: str | None = typer.Option(
        None,
        "--frax-profile",
        help=(
            "FRAX solver profile: 'emr' (default, contact='support') or "
            "'legacy' (resolves contact='off')."
        ),
    ),
    window_repair: bool | None = typer.Option(
        None,
        "--window-repair/--no-window-repair",
        help=("Flat FRAX only: enable 21-frame local B-spline SQP window repair (default: off)."),
    ),
    output_format: str | None = typer.Option(
        None,
        "--format",
        help="Optional output format override ('csv' or 'npz').",
    ),
    limit_frames: int | None = typer.Option(
        None,
        "--limit-frames",
        help="Optional per-clip frame cap for quick smoke runs.",
    ),
    human_height: float | None = typer.Option(
        None,
        "--human-height",
        help="Optional subject height in metres (passed to `hhtools retarget run`).",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Validate options and emit the launch preview without prompting or executing.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="With --dry-run, write one strict JSON launch specification to stdout.",
    ),
) -> None:
    """Launch the interactive FRAX/EMR retarget form or generate a dry-run launch spec."""
    if ctx.invoked_subcommand is not None:
        return

    if json_output and not dry_run:
        _emit_error(
            "--json requires --dry-run (non-interactive launch specification).", json_output=True
        )
        raise typer.Exit(code=2)

    try:
        (
            resolved_mode,
            resolved_contact,
            resolved_profile,
            resolved_fmt,
            resolved_cal,
        ) = _validate_pre_flags(
            mode=mode,
            contact_mode=contact_mode,
            frax_profile=frax_profile,
            window_repair=window_repair,
            output_format=output_format,
            calibration_reference=calibration_reference,
            limit_frames=limit_frames,
            human_height=human_height,
        )
    except TuiValidationError as err:
        _emit_error(str(err), json_output=json_output)
        raise typer.Exit(code=2) from err

    if dry_run:
        missing = [
            flag
            for flag, value in (
                ("--input", input_path),
                ("--robot", robot),
                ("--output", output),
            )
            if value is None
        ]
        if missing:
            _emit_error(
                f"--dry-run requires {', '.join(missing)} (non-interactive mode never prompts).",
                json_output=json_output,
            )
            raise typer.Exit(code=2)

        assert input_path is not None
        assert robot is not None
        assert output is not None
        try:
            spec = build_launch_spec(
                input_path=input_path,
                robot=robot,
                output_path=output,
                calibration_reference=resolved_cal,
                motion_mode=resolved_mode,
                frax_profile=resolved_profile,
                frax_contact_mode=resolved_contact,
                window_repair=window_repair,
                output_format=resolved_fmt,
                limit_frames=limit_frames,
                human_height=human_height,
                dry_run=True,
            )
        except TuiValidationError as err:
            _emit_error(str(err), json_output=json_output)
            raise typer.Exit(code=2) from err

        if json_output:
            typer.echo(spec.to_json())
        else:
            render_launch_summary(_make_console(), spec)
        raise typer.Exit(code=0)

    if not _can_prompt_interactively():
        _emit_error(
            "Interactive TUI requires a TTY. Pass --dry-run with --input, --robot, "
            "and --output (and optional --json) for non-interactive use, or run "
            "`hhtools retarget run` directly."
        )
        raise typer.Exit(code=2)

    console = _make_console()
    presets = discover_robots()
    try:
        exit_code = _run_interactive(
            console,
            presets=presets,
            input_path=input_path,
            robot=robot,
            calibration_reference=resolved_cal,
            output_path=output,
            motion_mode=resolved_mode,
            frax_profile=resolved_profile,
            frax_contact_mode=resolved_contact,
            window_repair=window_repair,
            output_format=resolved_fmt,
            limit_frames=limit_frames,
            human_height=human_height,
        )
    except TuiValidationError as err:
        _emit_error(str(err))
        raise typer.Exit(code=2) from err
    except KeyboardInterrupt:
        console.print(Text("\nInterrupted. No command was executed.", style=_WARN))
        raise typer.Exit(code=130) from None
    except EOFError:
        _emit_error("Input closed before confirmation; no command was executed.")
        raise typer.Exit(code=2) from None
    raise typer.Exit(code=exit_code)


__all__ = [
    "CALIBRATION_REFERENCES",
    "FRAX_CONTACT_MODES",
    "FRAX_PROFILES",
    "MOTION_MODES",
    "OUTPUT_FORMATS",
    "SUPPORTED_INPUT_EXTENSIONS",
    "LaunchSpec",
    "TuiValidationError",
    "app",
    "build_launch_spec",
    "discover_robots",
    "execute_launch_spec",
    "infer_calibration_reference",
    "render_launch_summary",
]
