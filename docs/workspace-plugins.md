# Compose workspace tasks from an agent

A researcher can keep the existing flat retargeter, switch to another solver,
or connect a different trainer without changing the app. Choose the smaller
extension point that matches the algorithm.

| Integration | Register | Good fit |
| --- | --- | --- |
| [Solver API](solver-plugins.md) | `hhtools.solvers` | Online pose solver or offline clip solver with the HHTools motion and robot contracts |
| [Worker API](task-plugins.md) | `hhtools.tasks.v1` | Different source formats, Python environments, converters, training CLIs and evaluators |
| Agent | `hhtools-workspace-mcp` | Discover approved capabilities, validate requests, submit jobs and pass verified results to another task |

The built-in `retarget` task retains the existing Frax preset behavior, including
the EMR profile. Solver IDs must appear in the project and worker allowlists.
A task may delegate computation to another environment, so an SMPL-X solver
can consume its own native data and return the same format as a built-in task.

## Try a CPU chain

Start with the RP1 variant of [the workspace setup](remote.md#run-locally).
Before starting the controller and worker, use a single environment with the
extras you need. An exact sync removes separately installed plugins.

```bash
uv sync --locked --extra workspace-agent --extra rtc --extra retarget
source .venv/bin/activate
uv pip install ./examples/plugins/clip_stats
hhtools plugins tasks clip_stats > "$PWD/.cache/lab/plugins.json"
```

Merge the exported `plugins` object into `projects.research` in `server.json`.
Only the controller reads this JSON. It doesn't import worker packages.
Merge these fields into the same project, retaining its existing tasks and
backend IDs. Include `stats.json` in the project's `downloads` list if clients
need to download it.

```json
{
  "tasks": {"retarget": ["clip"], "clip_stats": ["result"]},
  "links": [
    {"producer": "retarget", "artifact": "motion.npz", "consumer": "clip_stats", "asset_id": "result"}
  ]
}
```

Add the following binding inside `worker.json` under `tasks`. Use a unique ID
for the link. A local asset path with the same ID is rejected.

```json
{"clip_stats": {"handoff": {"result": "file"}}}
```

Start the services in separate shells. Run the MCP process using the same
environment variables in the agent's stdio server configuration.

```bash
hhtools remote serve "$PWD/.cache/lab/server.json"
# Second shell
.venv/bin/hhtools remote worker "$PWD/.cache/lab/worker.json"
# Agent process
export HHTOOLS_WORKSPACE=http://127.0.0.1:8010
export HHTOOLS_USER_TOKEN_FILE="$PWD/.cache/lab/user.token"
.venv/bin/hhtools-workspace-mcp
```

Use an absolute path to the executable and a private user token file with
mode 0600. Keep worker credentials on the compute node. Only loopback accepts
HTTP. Other origins require HTTPS. Existing local `hhtools-mcp` tools operate
separately.

1. Call `discover` to inspect permitted task IDs, asset IDs, solver choices,
   option schemas, resource classes and links. Discovery describes configuration.
   It provides no guarantee that a computing slot is available.
2. Use `preflight` with `{"request":{"kind":"retarget","asset_id":"clip"}}`.
   It checks policy and options without queuing work. Use the returned request
   with `submit` and a new `request_key`. Retry the same operation with the same
   key. A different payload requires another key.
3. Call `status` with the returned `job_id`. After success, find `motion.npz`
   in its `artifacts` array. Pass the whole receipt unchanged as `source.artifact`
   and the job's `id` as `source.job_id`. The following is a template for the
   second preflight. Substitute the actual values including the size.
4. Submit the checked request with a fresh key. Inspect the new job for
   `stats.json`. Use `jobs` to recover IDs and `cancel_job` to request cancellation.
   Stop on `lost` and ask the operator to reconcile the process before retrying.

```json
{
  "request": {
    "kind": "clip_stats",
    "asset_id": "result",
    "source": {
      "job_id": "<32 hex digits>",
      "artifact": {"id": "motion.npz", "size_bytes": 1234, "sha256": "<64 hex digits>"}
    }
  }
}
```

## Bring a different solver or trainer

Install only the trusted adapters needed by each node. The upstream tools,
robot assets and any licensed human models are provisioned separately. Pin
each upstream checkout and its own interpreter in the worker environment.

```bash
uv pip install ./examples/plugins/umr ./examples/plugins/supermimic
hhtools plugins tasks umr supermimic_prepare supermimic
```

| Task | Input | Worker settings | Output |
| --- | --- | --- | --- |
| [umr](../examples/plugins/umr/hhtools_umr.py) | Registered UMR-compatible SMPL-X data file | Absolute paths for `repo`, `python`, `config`, `mjcf`, `slots` | `motion.npz` in robot.v1 |
| [supermimic_prepare](../examples/plugins/supermimic/hhtools_supermimic.py) | G1 robot.v1 file | Dedicated `python` with the trainer installed | `input.npz` in supermimic.g1 |
| supermimic | Flat directory of prepared G1 clips | Same interpreter, optional `max_iterations`, `max_num_envs` and `max_seed` | `config.json` and `ckpt_latest.pt` |
| [prepare and train](partymimic.md) | RP1 robot.v1 file, then a party.rp1 directory | PartyMimic environment and robot model | One RP1 policy for the chosen library |

[UMR](https://github.com/hanyang9/UMR) requires the SMPL-X data, slot definition
and matching robot XML. Supply an MJCF with an existing free root. The adapter
uses the upstream surface-vector script on CPU, preserves contiguous frame IDs
and converts the quaternion from wxyz to xyzw. This is a task with its own input
contract. It does not accept arbitrary BVH files.

The training adapter targets [SuperMimic-Reproduced](https://github.com/CuboiLeo/SuperMimic-Reproduced/tree/d9be385b3eeb13a638fb33fb200d3bfd9be9839f).
It requires a 29-joint Unitree G1 trajectory. The converter maps names to the
trainer's order, resamples to 50 Hz and runs MuJoCo forward kinematics. A
28-joint RP1 trajectory belongs on the PartyMimic path. The trainer uses one
operator-assigned GPU and checks the requested iteration count and final
positive update count before accepting the checkpoint.

For a G1 workflow merge the exported manifests into the project, add the
task bindings and configure two links.

```json
{
  "tasks": {"umr": ["sequence"], "supermimic_prepare": ["converted"], "supermimic": ["prepared"]},
  "links": [
    {"producer": "umr", "artifact": "motion.npz", "consumer": "supermimic_prepare", "asset_id": "converted"},
    {"producer": "supermimic_prepare", "artifact": "input.npz", "consumer": "supermimic", "asset_id": "prepared"}
  ]
}
```

Bind `umr.assets.sequence` to an approved file on CPU. On a CPU worker set
`supermimic_prepare.handoff` to `{"converted":"file"}`. On an allocated GPU
worker set `supermimic.handoff` to `{"prepared":"library"}`. The latter creates
a one-clip directory. To train one policy on an entire library, register an
existing directory of validated clips with a separate local asset ID. Configure
the GPU UUID and admission rules as in [the worker guide](remote.md#assign-a-worker).
After setting budgets, export the effective contract using
`hhtools plugins tasks supermimic --worker /private/gpu.json` and use that
manifest in the controller. Export only from trusted worker packages.

## What the controller checks

- Each link names one allowed producer, output, consumer and input ID. Output
  format and input format must match. Robot-specific checks run on the worker.
  The browser and native submission forms list independent assets only.
  Use MCP or the HTTP API to supply a source receipt.
  Chaining is explicit. One successful job alone cannot trigger GPU training.
- Every handoff requires a successful same-project job, the exact receipt,
  a positive size up to 128 MiB and an approved NPZ output. Workers must share
  the project's private artifact root. During the lease the worker verifies
  the bytes against SHA-256, then stages them inside the new job directory.
  Checkpoints stay in the operator's registered storage.
- Declare a task's `manifest` as a dictionary or a function of worker settings.
  It contains a version, resource, input format, outputs and an inline JSON
  Schema for options. Change the version when the implementation changes.
  The digest covers only this contract. Changes to executable code alone
  leave the digest unchanged. Install trusted packages
  from pinned sources. Legacy tasks without a manifest stay outside MCP.
- A manifest-bearing worker can claim only matching jobs. A different worker
  version leaves the job queued for a compatible node. Restarting the single
  controller with an incompatible policy fails stale queued jobs with
  `CONTRACT_CHANGED`. It leaves active jobs and their leases alone. Inspect the
  new contract before resubmitting.
