# PartyMimic RP1 jobs

These worker tasks target [PartyMimic b883605](https://github.com/Roboparty/PartyMimic/tree/b8836053acb2f096477b896dd5231e498f073aa9).
Use one approved motion directory per policy. A request selects an asset ID and
bounded options. The operator chooses the files, Python installation and trusted
checkpoints. The [control service](remote-control.md) owns leases and cancellation.

| Task | Assigned slot | Input | Receipt IDs |
| --- | --- | --- | --- |
| `prepare` | CPU | HHTools RP1 NPZ or a flat directory | `manifest.json`, plus `input.npz` for one clip |
| `train` | One GPU | Flat PartyMimic RP1 motion directory | `train_log.csv`, `last.pt`, `args.json` |
| `evaluate` | One GPU | Flat PartyMimic RP1 motion directory | `evaluation.json`, optionally `replay.npz` and a single-clip `motion.npz` |

The operator registers the prepared library for the next task after verifying
its manifest. A completed training job similarly needs an explicit checkpoint
registration before evaluation or resume. The controller does not promote
arbitrary outputs to trusted inputs.

## Convert on CPU

Use the same expanded RP1 28-joint MJCF as the PartyMimic installation.
One local invocation uses the HHTools environment.

```sh
python -m hhtools.remote.partymimic \
    --asset /srv/project/rp1-export \
    --mjcf /srv/PartyMimic/data/rp1_28dof_mjlab/rp1_28dof.xml \
    --output /srv/project/prepared
```

The equivalent CPU worker `tasks` entry and job body follow.

```json
{
  "prepare": {
    "assets": {"rp1-export": "/srv/project/rp1-export"},
    "settings": {"mjcf": "/srv/PartyMimic/data/rp1_28dof_mjlab/rp1_28dof.xml"}
  }
}
```

```json
{"kind":"prepare","asset_id":"rp1-export","options":{}}
```

Use regular, immutable, non-hidden `.npz` files directly in the selected
directory. Subdirectories are excluded. The converter loads arrays through
[NumPy with pickle disabled](https://numpy.org/doc/stable/reference/generated/numpy.load.html).
Each input must contain finite `joint_q` values, named `dof_names`, an explicit
`root_quat_format` of `xyzw`, and `fps` or `sample_rate`. When both rates exist
they must agree. Root translation occupies columns 0–2. The next four values
are the quaternion. Each following column belongs to one named joint.

The converter matches the 28 unique model joints by name in MJCF traversal
order and counts omitted channels. It validates quaternion norms, normalizes
roundoff and reorders to `wxyz`. For T source samples it writes `body_pos_w`
of shape (T, 1, 3), `body_quat_w` of shape (T, 1, 4), `joint_pos` of shape
(T, 28) and a one-element `fps` array. Source frames and clip boundaries stay
intact. [PartyMimic MotionLib](https://github.com/Roboparty/PartyMimic/blob/b8836053acb2f096477b896dd5231e498f073aa9/src/partymimic/motion.py)
resamples each clip independently at 50 Hz. Clips must yield at least two
control samples for the upstream finite differences.

The published `motions/` directory contains only the converted clips.
`manifest.json` lists the input and output SHA-256 digests in sorted source
order, source rates, frame counts, joint order and MJCF digest. For one clip,
`input.npz` in the job root also refers to the converted file. Use a fresh
output directory for each run. Never train from a directory lacking its
completed manifest when using this converter.

## Train and evaluate on a GPU

Prepare a separate PartyMimic environment and its RP1 model assets following
the [upstream installation guide](https://github.com/Roboparty/PartyMimic/blob/b8836053acb2f096477b896dd5231e498f073aa9/README.md).
The independent Python executable must be absolute. Supply `workdir` pointing
at the trusted checkout to use its `src/` layout. Keep executable code,
checkpoints and operator configuration outside user-writable asset directories.
Use a GPU slot explicitly assigned by the operator. The worker checks occupancy,
takes the local slot lock and selects one device for the subprocess.

A GPU worker might have this `tasks` mapping. The paths are operator-local
examples for a reviewed prepared library and compatible checkpoints.

```json
{
  "train": {
    "assets": {"rp1-library": "/srv/project/prepared/motions"},
    "settings": {
      "python": "/srv/PartyMimic/.venv/bin/python",
      "workdir": "/srv/PartyMimic",
      "max_iterations": 12000,
      "max_num_envs": 2048,
      "checkpoints": {
        "baseline": "/srv/PartyMimic/checkpoints/rp1_mlp.pt",
        "previous": "/srv/project/trusted/last.pt"
      }
    }
  },
  "evaluate": {
    "assets": {"rp1-library": "/srv/project/prepared/motions"},
    "settings": {
      "python": "/srv/PartyMimic/.venv/bin/python",
      "workdir": "/srv/PartyMimic",
      "mjcf": "/srv/PartyMimic/data/rp1_28dof_mjlab/rp1_28dof.xml",
      "checkpoints": {"trained": "/srv/project/trusted/last.pt"}
    }
  }
}
```

The first example fine-tunes a compatible trusted model. Omit `init` to start
from scratch. The second example resumes from a complete training checkpoint.
The third evaluates one frozen model from frame zero of every clip.

```json
{"kind":"train","asset_id":"rp1-library","options":{"init":"baseline","iterations":1500,"num_envs":2048,"seed":0}}
```

```json
{"kind":"train","asset_id":"rp1-library","options":{"resume":"previous","iterations":3000,"num_envs":2048,"seed":0}}
```

```json
{"kind":"evaluate","asset_id":"rp1-library","options":{"checkpoint":"trained","record":true,"seed":0}}
```

The worker runs fixed argument vectors for
[partymimic.train](https://github.com/Roboparty/PartyMimic/blob/b8836053acb2f096477b896dd5231e498f073aa9/src/partymimic/train.py)
and [partymimic.evaluate](https://github.com/Roboparty/PartyMimic/blob/b8836053acb2f096477b896dd5231e498f073aa9/src/partymimic/evaluate.py).
Browser options cannot select a module, executable, hook, device, model file,
log path or arbitrary flag. The trainer uses RP1 with the joint interface,
keypoint observation errors and the matching RP1 wrist, lag and dynamics
settings. Defaults are 1,500 total iterations, 2,048 environments and seed 0.
Worker limits default to 12,000 iterations and 4,096 environments. Choose
smaller limits for the available memory. The evaluator runs the library
concurrently. Plan capacity for clip count and maximum clip length, especially
when recording trajectories.

## Play a recorded evaluation in the browser

For a single-clip library, the operator can set `evaluate.settings.mjcf` to the
same expanded 28-DOF RP1 XML used by the evaluator. Enable RTC on the workspace
and point the project's `replay_xml` at a matching model with its meshes
available to the controller. Submit the `evaluate` job with `record: true`.
After the evaluator exits, the worker preserves the native `replay.npz` and
registers a separate HHTools `motion.npz` with its own digest. Open the
completed job in the workspace to play it. The current viewer accepts up to
300,000 poses and limits compressed and expanded archives to 128 MiB.

The [upstream recording loop](https://github.com/Roboparty/PartyMimic/blob/b8836053acb2f096477b896dd5231e498f073aa9/src/partymimic/evaluate.py#L121-L156)
samples the simulated robot **before** each control step. The converter uses
`root_p`, `root_quat` and `q` for the live steps only. Joint names follow MJCF
order. The [upstream rotation helper](https://github.com/Roboparty/PartyMimic/blob/b8836053acb2f096477b896dd5231e498f073aa9/src/partymimic/rotations.py)
returns `wxyz`. The workspace export stores `xyzw` at the simulator's 50 Hz.
A normal rollout with L resampled reference poses therefore contributes L − 1
recorded poses. Early termination shortens that sequence. The converter never
appends a reference frame or synthesizes a final state.

Only a continuous `alive` prefix starting at frame zero is accepted. A mismatch
in the clip identity, step indices, environment count or pose shapes fails
verification and leaves the original recording available on the worker.
Multi-clip evaluations and evaluations without `settings.mjcf` keep the native
recording without loading its arrays for a preview. When recording is disabled,
the only evaluation receipt is `evaluation.json`.

## Resume and inspect

- `init` and `resume` are mutually exclusive checkpoint IDs. Upstream restores
  Python objects from training checkpoints, so approve only trusted files with
  independently checked provenance. Never register a user-supplied pickle or
  point the checkpoint mapping into the motion library.
- Resume requires full optimizer state from `last.pt` and the same compatible
  library, model, configuration and sampler layout. Set `iterations` higher
  than the completed iteration. For example, resuming at 1,500 with target
  3,000 requests 1,500 more updates. Upstream recreates the replay buffer,
  simulation state and random streams. It writes the full state at normal
  completion. Intermediate policy snapshots alone cannot resume a run.
- Each attempt receives a fresh directory. The adapter seeds the CSV header on
  resume so the pinned writer can append its extended metrics. The observer
  reads complete rows from the tail, reports the absolute iteration fraction
  and sends up to 12 finite metrics. The full history stays in `train_log.csv`.
- Keep the matching `args.json` beside the evaluation checkpoint. The upstream
  evaluator reads that directory to reconstruct the observation interface.
  Both the arguments and model can contain private host paths. Keep them in
  project-private storage. `evaluation.json` includes per-clip normalized
  return, failure and progress. Recording is off unless `record` is true.

Run `uv run pytest -q tests/test_partymimic_adapter.py` for CPU conversion,
argument validation, checkpoint selection and progress checks. The tests use
synthetic data and never start the trainer or evaluator.
