# Add a CPU task to a remote worker

The [clip_stats example](../examples/plugins/clip_stats/hhtools_clip_stats.py) is an independently installed Python package. It reads one registered HHTools robot NPZ and returns one artifact, `stats.json`. It uses NumPy on an assigned CPU slot. The controller, worker and main HHTools package require no changes.

For a complete agent-driven workflow see [workspace plugins](workspace-plugins.md).

## Install and check discovery

Use a dedicated worker environment with HHTools remote support. From the HHTools repository, run these commands on the worker.

```sh
uv sync --extra remote
uv pip install ./examples/plugins/clip_stats
.venv/bin/python -c 'from hhtools.remote.tasks import resolve_task
print(resolve_task("clip_stats").__module__)'
```

The last command should print `hhtools_clip_stats`. Use the environment's executable after installation, since an exact project sync can remove optional packages. On Windows, use the executables in `.venv/Scripts`.

A package declares a [Python entry point](https://packaging.python.org/en/latest/specifications/entry-points/) in its own `pyproject.toml`.

```toml
[project.entry-points."hhtools.tasks.v1"]
clip_stats = "hhtools_clip_stats:factory"
```

The [worker API](../hhtools/remote/tasks.py) calls `factory(context: TaskContext) -> Invocation`. A worker loads only configured task kinds and requires a single matching provider. Built-ins keep their own implementations. Administrator-reviewed Python code runs inside the worker when it resolves a factory. Only install packages trusted by the operator.

## Authorize and submit

Use the [remote deployment guide](remote-control.md) to provision user and worker credentials. Run `.venv/bin/hhtools plugins tasks clip_stats` and merge its `plugins` map into the controller's project policy. In the same policy, add `"clip_stats": ["dance-01"]` to the `tasks` map. If the policy also restricts `kinds` or `asset_ids`, include the new task and asset there. On the worker, map that identifier to the absolute path of a robot NPZ produced by a solver, for instance [the GMR example](solver-plugins.md).

The following worker configuration assumes that the assigned credential grants `cpu:0`, the artifact root exists, and the token is stored in a private file. Replace the example controller and paths with operator-controlled values.

```json
{
  "server": "https://controller.example.org",
  "project": "demo",
  "worker_id": "node-01",
  "resource": "cpu:0",
  "token_file": "/private/worker.token",
  "state_dir": "/private/node-01",
  "artifact_root": "/shared/private-results",
  "tasks": {
    "clip_stats": {
      "assets": {"dance-01": "/motions/dance-01.npz"}
    }
  }
}
```

Launch `.venv/bin/hhtools remote worker worker.json`. Submit the following body to `POST /api/remote/v1/jobs` using a user credential and a unique `Idempotency-Key`. Reuse that key only to retry the same submission.

```json
{"kind":"clip_stats","asset_id":"dance-01","options":{}}
```

Poll `GET /api/remote/v1/jobs/{id}`. The success receipt names `stats.json`, its byte count and SHA-256. The artifact lives under `artifact_root/project/job-id/`. The executor retains its own private log separately. The example rejects all options and settings and cannot be scheduled on a GPU slot. The worker supplies the asset and job directory. The factory passes a fixed argument vector to the interpreter in isolated mode. The child never accepts a command, output name or import path from a request.

## Input and output contract

Use a floating-base robot clip with revolute joint angles in radians. The input matrix has one row per frame. The first seven columns hold translation in metres and a unit quaternion. The remaining 1 to 256 columns hold joint coordinates. The reader checks the dimensions, numeric type, finiteness, unit quaternion norms and declared payload sizes before calculating statistics. It accepts NPY v1 and v2 members, limits the motion array to 8,388,608 elements and 64 MiB, limits each metadata payload to 256 KiB, and never unpickles arrays. Other NPZ members are ignored.

Legacy files may use `qpos` or `q` in place of `joint_q`, and `fps` or `framerate` in place of `sample_rate`. The first present key in each group wins. Both xyzw and wxyz work for this calculation. A missing rate yields null for rate and duration. A missing name list yields null for `dof_names` and leaves joint results in matrix order.

The report has schema `hhtools.clip_stats.v1`. The `units` map records metres, radians, seconds and hertz. A reader should check the schema before interpreting the fields.

| Field | Meaning |
| --- | --- |
| `source_array`, `frames`, `dofs`, `dof_names` | Selected NPZ key, sample count, angular coordinate count and ordered labels |
| `sample_rate_hz`, `duration_s` | Sampling rate and elapsed time from the first sample to the last, calculated as `(frames - 1) / sample_rate_hz` |
| `root_path_m`, `root_displacement_m` | Cumulative 3D travel and straight-line distance from first to last position |
| `root_range_xyz_m` | Peak-to-peak translation along each world axis |
| `root_rotation_path_rad` | Sum of shortest relative rotation angles between adjacent root orientations, invariant to quaternion sign flips |
| `joint_range_rad` | Maximum minus minimum per joint in stored coordinate order, without unwrapping |

## Test an independent extension

Run `.venv/bin/python -m pytest -q tests/plugins/test_task_example.py` in the development environment. The installation test uses `uv`, setuptools 72 or later and the remote extras. It copies the example to a temporary directory, installs it offline into an isolated target, exercises the in-process controller and a real worker subprocess, then verifies the receipt against the output bytes. Other cases cover legacy inputs, a single frame, invalid arrays and output overwrite protection.

For another task, choose a new task ID, declare it under `hhtools.tasks.v1`, validate the exact options and operator settings inside the factory, then return fixed arguments and relative artifact leaf names. Keep the expensive computation in the launched process so lease cancellation and timeout handling remain effective. Solver implementations that supply poses directly can instead use the [solver SDK](solver-plugins.md).
