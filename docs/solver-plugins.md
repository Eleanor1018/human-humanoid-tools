# Solver plugins

The existing `retarget run` path and its default solver selection are unchanged. A plugin can supply a session for causal body tracking, a function for an entire clip, or both. The built-in FRAX streaming backend remains the default. Template code lives in [examples/plugins/gmr](../examples/plugins/gmr).

## Run the GMR example

The [GMR adapter](../examples/plugins/gmr/hhtools_gmr.py) targets the 29-DOF Unitree G1 and full-body LAFAN1 motion. It requires a local G1 URDF or an installed `g1_29dof` preset. Its IK uses GMR's own MJCF. The adapter verifies the joint names and qpos indices and reorders the result to the selected URDF's DOF order. RP1, sparse trackers, hand tracking, terrain and objects are outside this example's scope.

Use an isolated Python 3.12 or 3.13 environment with HHTools and its robot and web extras. Run from the HHTools source directory. An editable [GMR source checkout](https://github.com/YanjieZe/GMR/tree/25f56db79ac411258b377b6d4ccba0c8ff3372ac) keeps its adjacent robot assets available. The commands install only the GMR dependencies needed for streaming and omit the optional external tracking SDK.

```sh
uv sync --extra robot --extra web
git clone --filter=blob:none --sparse https://github.com/YanjieZe/GMR.git .cache/GMR
git -C .cache/GMR sparse-checkout set general_motion_retargeting assets/unitree_g1
git -C .cache/GMR checkout --detach 25f56db79ac411258b377b6d4ccba0c8ff3372ac
uv pip install --no-deps -e .cache/GMR
uv pip install ./examples/plugins/gmr
.venv/bin/hhtools plugins list --json

.venv/bin/hhtools teleop replay assets/motions/mimic/LAFAN/dance1_subject2.bvh \
  --robot g1_29dof --backend gmr --skeleton lafan1 --mode full --hands off \
  --output outputs/gmr-stream.npz --report-json outputs/gmr-latency.json

.venv/bin/hhtools plugins run assets/motions/mimic/LAFAN/dance1_subject2.bvh \
  --robot g1_29dof --backend gmr --skeleton lafan1 --output outputs/gmr-clip.npz
```

Use the environment's executable after installing the optional packages. A fresh exact project sync can remove those packages. The adapter appears in `plugins list` only after installing the example package. If you see an unavailable provider, inspect its `reason` before starting a session. On Windows, use `.venv/Scripts/hhtools.exe`. For a path-based preset, pass `--robot /path/to/g1_29dof.urdf`. The example accepts the `g1_29dof` and `unitree_g1` presets, plus a URDF named `g1_29dof.urdf` even when automatic registration derives the preset ID from the containing folder. The solver still requires the 29 matching joint names. Use distinct output paths. NPZ uses the existing HHTools export schema. CSV and PKL are also supported. The clip entry point reuses the same streaming solver at source rate. Run the optional real-model comparison with `HHTOOLS_TEST_G1_URDF=/path/to/g1_29dof.urdf .venv/bin/python -m pytest tests/plugins/test_gmr_live.py` when pytest is installed.

LAFAN1 positions are metres in the right-handed Z-up world. The input rotation order is xyzw. The adapter uses the [upstream ankle position and toe orientation convention](https://github.com/YanjieZe/GMR/blob/25f56db79ac411258b377b6d4ccba0c8ff3372ac/general_motion_retargeting/utils/lafan1.py), converts each rotation to wxyz for GMR, then converts the floating root back to xyzw. Stature defaults to 1.75 m. For streaming, configure `--human-height` or `human_height_m` before opening a session. Mapping and rotation offsets come from GMR. Calibration checks the input and resets the pose. HHTools filters tracker input with the existing causal conditioner. GMR uses its own model timestep for IK and keeps its pose between steps. The adapter reports floor and self-collision constraints as inactive. A successful kinematic replay does not establish physical tracking or hardware safety.

## Python use

Import from the stable `hhtools.plugins` package. The [implementation](../hhtools/retarget/plugins) lives in the retarget layer. These examples use the installed robot preset and the same input as the CLI.

```python
from pathlib import Path

from hhtools.io import load_motion
from hhtools.plugins import run_offline
from hhtools.retarget.teleop import TeleopConfig, TeleopEngine
from hhtools.robot.loader import load_robot
from hhtools.robot.registry import get

robot = load_robot(get("g1_29dof"), compile_mjcf=False)
motion = load_motion(Path("assets/motions/mimic/LAFAN/dance1_subject2.bvh"))
result = run_offline("gmr", motion, robot, skeleton="lafan1")
config = TeleopConfig(
    backend="gmr", skeleton="lafan1", mode="full",
    hands_mode="off", nominal_fps=motion.framerate,
)
with TeleopEngine(robot, config) as engine:
    replay, timings = engine.replay_motion(motion)
print(result.joint_q.shape, replay.joint_q.shape, timings.p99_ms)
```

For a live source, call `engine.warmup("full")` once, then `engine.step(frame, allow_lazy_compile=False)` for each `TeleopFrame`. Reset the session at clip boundaries. Use `teleop replay --report-json` on recorded LAFAN1 motion to profile GMR. The synthetic `teleop bench` command uses the built-in FRAX robot geometry.

## WebSocket use

Only trusted Python packages should be installed. Plugins run as Python code in the host process. Enable additional solver IDs on the **server** through `HHTOOLS_ALLOWED_SOLVER_PLUGINS=gmr` or a comma-separated list of exact IDs. The default exposes only built-in FRAX. Wildcards do not grant access. Use `hhtools plugins list --remote --json` in that environment to inspect the allowlist. Local discovery loads installed entry point descriptors. Remote discovery checks the allowlist before loading a descriptor. Neither route accepts module paths, source code, dependency installs or a client-supplied allowlist.

Inspect `GET /api/teleop/capabilities` for the per-backend mode, skeleton and robot lists in `backends`. The existing local `/ws/teleop` origin, host, token and session limits still apply. Send this configuration after opening the socket.

```json
{
  "type": "configure",
  "robot": "g1_29dof",
  "backend": "gmr",
  "mode": "full",
  "hands": "off",
  "skeleton": "lafan1",
  "human_height_m": 1.75,
  "nominal_fps": 30
}
```

Wait for `configured`, then send one `frame` per observation with `seq`, `dt` in seconds and `poses` mapping canonical names to `[[x,y,z],[qx,qy,qz,qw]]`. Supply `pelvis`, `chest` (Spine2) and both left and right versions of `hip`, `knee`, `ankle`, `foot` (toe), `shoulder` (upper arm), `elbow` and `wrist` using prefixes such as `left_ankle`. The adapter rejects missing required trackers after the conditioner's dropout grace period. A `reset` clears the solver state and filters. Reconfiguration and disconnect release the session. Each external solver session owns its mutable state and bypasses the FRAX compiled cache.

Steady-state latency statistics exclude the initial step, loading, transport and rendering. They cover the most recent 2,000 steps by default. GMR does not expose the FRAX QP diagnostics. Corresponding optional values in pose replies are JSON null.

## Dispatch a clip from a private worker

Install the plugin and GMR on the worker, set `HHTOOLS_ALLOWED_SOLVER_PLUGINS=gmr` for the worker process, and start it with the same environment's `hhtools` executable. The worker invokes a separate Python process with a reduced environment. Install packages in its interpreter and register the robot in its robot library, for example `$XDG_CONFIG_HOME/hhtools/robots/g1_29dof/`. A temporary `PYTHONPATH` or `HHTOOLS_ROBOT_PATH` will not reach the child.

Add the following entry under `tasks` in the [worker configuration](remote-control.md). Register only operator-approved files and allow the same task and asset in the project policy.

```json
{
  "retarget": {
    "assets": {"dance-01": "/motions/dance1_subject2.bvh"},
    "settings": {"backend": "gmr", "skeleton": "lafan1", "robot": "g1_29dof"}
  }
}
```

Submit `{"kind":"retarget","asset_id":"dance-01","options":{}}` to the controller. If the operator configured GMR as a named alternative instead, select it using `"options":{"backend":"gmr"}`. The worker processes the complete clip and returns a receipt for `motion.npz`. It rejects `limit_frames` for plugins. The existing local teleop socket and remote job service have separate access controls. The WebRTC replay service consumes a trajectory after export.

## Author a provider

Declare a [Python entry point](https://packaging.python.org/en/latest/specifications/entry-points/) referring to a lightweight `hhtools.plugins.SolverPlugin` descriptor. Keep heavy imports inside the stream factory or clip function.

```toml
[project.entry-points."hhtools.solvers"]
my_solver = "my_package:plugin"
```

```python
from hhtools.plugins import SolverPlugin

plugin = SolverPlugin(
    id="my_solver", label="My solver", version="1.0.0", api_version=1,
    modes=("full",), robots=("g1_29dof",), skeletons=("lafan1",),
    stream_factory=Session, offline=solve_clip, dependencies=("my_runtime",),
)
```

- Descriptors must match the registered lowercase ID. Duplicate external IDs fail closed. Built-in and reserved names cannot be replaced. Discovery reports missing import names, failed asset probes and incompatible API versions independently. Availability is a lightweight preflight. Native initialization and robot compatibility are checked when opening a session.
- The [SDK](../hhtools/retarget/plugins/api.py) defines `StreamContext`, `StreamingSolver`, `BodyStep` and `OfflineSolver`. A stream factory returns a fresh session implementing `warmup`, `calibrate`, `step`, `reset` and `close`. Consume only the current conditioned poses and prior state. Return one finite `BodyStep.joint_q` in xyz, xyzw, then `robot.dof_names()` order. Keep solver caches private. Callers should use `with TeleopEngine(robot, config) as engine`.
- A clip function takes `(motion, robot, *, skeleton, options)` and returns a `RetargetedMotion` with unchanged frame count and rate, seven root coordinates and the expected DOF names. The `run_offline` host validates metadata, dimensions, finiteness and quaternion norms. A descriptor may set `urdf_stems` to allow exact model filenames in addition to preset IDs. Check actual DOFs in the factory before solving. An optional `validate_motion` callback may inspect skeleton metadata before solving. Streaming callbacks must avoid future frames.
- Server integrations must check `require_remote_backend(id)` before invoking an external stream or CLI command. In-process clip consumers can use `run_offline(..., remote=True)`. Pin deployments in separate environments if solver dependencies conflict. The plugin ABI provides compatibility checks and error reporting, without process isolation.

## Scene compatibility

A plugin receiving a whole clip defaults to flat motion. Set `supports_objects`
to consume `Motion.objects` or `supports_terrain` to consume `Motion.terrain`.
A motion with both requires both flags. The SDK checks these capabilities
before calling the plugin. Use `validate_motion` to reject unsupported prop
types, scene conventions or tracker layouts. Keep contact optimization,
collision models and scene initialization in the plugin. A pose stream alone
does not carry a scene, so the flags apply only to the clip entry point.

The supplied GMR example claims neither capability. The sample flags and
contract tests do not imply that HOI or HSI has passed algorithm validation.
The remote portable export and browser replay cover the robot trajectory.
An experiment requiring scene outputs should preserve the full results in its
own task directory and declare its allowed artifact names explicitly.
