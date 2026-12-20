# HHTools research workspace

A researcher can submit work from a laptop, close the tab and open the result on
a phone. The controller owns jobs and credentials. Compute nodes make outbound
requests for work in their assigned slots. The browser and [native mobile apps](../mobile/README.md) can start a separate
WebRTC session to inspect a completed trajectory or
[operate a dedicated HHTools WebUI](webrtc.md#stream-a-full-hhtools-instance).
Agents can [discover and combine approved tasks](workspace-plugins.md) through MCP.

| Component | Extension point | Guide |
| --- | --- | --- |
| 1. Retargeting | Clip and causal solver APIs, GMR example | [Solver plugins](solver-plugins.md) |
| 2. Clients | React, SwiftUI and Jetpack Compose clients sharing a project API | [Remote jobs](remote-control.md) |
| 3. Compute | Persistent queue, worker leases, task processes | [Operator setup](#assign-a-worker) |
| 4. Playback | MuJoCo MJCF and NPZ, aiortc video and controls | [WebRTC](webrtc.md) |
| 5. Training | Prepare, train, resume and evaluate one RP1 policy | [PartyMimic](partymimic.md) |
| 6. Extensions | Separately installed Python distributions | [Task plugin tutorial](task-plugins.md) |

[Architecture and decisions](infra-architecture.md) describes the ownership
boundaries. Existing desktop, WebUI, Agent and flat retarget commands still
run independently. HOI and HSI experiments stay on their own branches.

## Run locally

Use a checkout with the shipped frontend assets, Python 3.13 and uv.
The following example assumes an installed RP1 robot preset. Adjust the
absolute path to the corresponding PartyMimic checkout. Keep the MJCF and its
referenced assets together. The RP1 preset and replay model must have the same
named joints. Use a new private workspace directory for each initialization.

```bash
uv sync --locked --python 3.13 --extra rtc --extra retarget
source .venv/bin/activate
ws="$PWD/.cache/lab"
hhtools remote init "$ws" \
  --asset assets/motions/mimic/LAFAN/dance1_subject2.bvh \
  --robot rp1 --skeleton lafan_bvh \
  --replay-xml /srv/PartyMimic/data/rp1_28dof_mjlab/rp1_28dof.xml
hhtools remote serve "$ws/server.json"
```

For an installation without a robot preset, omit `--robot`, `--skeleton` and
`--replay-xml` and use `--rtc`. This enables motion inspection and a built-in
MuJoCo demonstration. Without streaming, use the `remote` extra and omit all
RTC flags. Start the CPU worker from the checkout in a second terminal.

```bash
.venv/bin/hhtools remote worker "$PWD/.cache/lab/worker.json"
```

1. Open [the local console](http://127.0.0.1:8010/) and enter the contents of
   `.cache/lab/user.token`. Keep the worker token on the compute host.
2. Choose **New job → Inspect → clip**. Reopen the console after submission.
   The completed job exposes a small `summary.json` file.
3. With the RP1 setup, choose **Retarget → frax**, set the frame limit to 48
   and submit. Select the completed job and press **Play**. Drag to orbit,
   seek or pause. Disconnecting the stream leaves jobs untouched.
4. Download `motion.npz` to inspect the result. The worker retains the original
   CLI export separately. Only trajectory arrays and format fields are copied
   to the downloadable file. Free-form metadata and file paths stay private.

The example generates a 12-hour user credential and a 7-day worker credential.
The browser holds the user token in memory. A reload requires signing in again.
See [provisioning and rotation](remote-control.md#provisioning) before longer
runs. Keep both the private configuration and the SQLite database out of Git.
Use the same port in `init --port` and `serve --port` if overriding 8010.
For development, rebuild the included frontend with `npm ci` and `npm run build`
in `hhtools/web/frontend`.

## Assign a worker

Use one controller process, a **local** database and a private shared artifact
root. The researcher and worker credentials have separate roles. Members of a
project share jobs and cancellation rights. Use separate projects for separate
teams. Only operators configure assets, Python environments and checkpoints.
Do not expose the local desktop API. The worker executes trusted installed code
under its OS account. Use an isolated account or container with minimal access.

For another host, keep `server.json` and SQLite on the controller. Publish the
controller through a private same-origin HTTPS reverse proxy and use that URL as
the worker's `server`. The browser uses the same URL. Allow WebRTC media traffic
or provision an approved [TURN relay](webrtc.md#network-and-access). Workers
need no inbound port. Put each worker token in its own private local file. Mount
the project artifact root on both machines and ensure filesystem identities
actually match. Only the relative `project/job-id` path needs to be identical.

An example operator configuration for a GPU worker follows. Replace paths,
the GPU UUID and identifiers with actual allocations. Add a separate worker
credential in the controller for subject `node7`, project `research` and
resource `gpu:3`. The operator must reserve the device with the site's
scheduler first. Keep the same globally unique subject per physical host
and the same private local `state_dir` across its slots and projects.

```json
{
  "server": "https://lab.example.org",
  "project": "research",
  "worker_id": "node7",
  "token_file": "/var/lib/hhtools/node7.token",
  "state_dir": "/var/lib/hhtools/slots",
  "artifact_root": "/mnt/private/artifacts",
  "resource": "gpu:3",
  "allocation": {
    "gpu_uuid": "GPU-12345678-1234-1234-1234-123456789abc",
    "min_free_mib": 8192,
    "max_used_mib": 256
  },
  "min_free_bytes": 21474836480,
  "tasks": {
    "retarget": {
      "assets": {"clip": "/srv/motions/dance1_subject2.bvh"},
      "settings": {"robot": "rp1", "skeleton": "lafan_bvh", "backend": "frax"}
    }
  }
}
```

Each process handles one slot. CPU slots hide CUDA from the task. A GPU worker
checks the device UUID, visibility, utilization, active compute processes and
memory three times before claiming. It rechecks before starting a subprocess.
A transient conflict can clear within 30 seconds. A persistent conflict ends
the attempt with `SLOT_BUSY` without launching the job. The free-space check
covers the artifact filesystem. The operator must provision sufficient local
scratch space, shared memory and wall time for each job independently.

The worker polls configured task and asset pairs. Both ends must agree on their
IDs. Set a project policy such as the following in `server.json` under
`projects.research`. For a second solver, also set
`tasks.retarget.settings.alternatives` on an eligible worker, for example
`{"newton":{"robot":"rp1","skeleton":"lafan_bvh"}}`. Install the matching
dependencies on that worker. An external solver additionally requires the
[server allowlist](solver-plugins.md). Give robots with different joint sets
their own project and matching `replay_xml`.

```json
{
  "tasks": {"inspect": ["clip"], "retarget": ["clip"]},
  "backends": ["frax", "newton"],
  "max_running": 2,
  "max_queued": 100,
  "replay_xml": "/srv/models/rp1.xml"
}
```

The first configured backend is pinned on submission if the user omits it.
An empty list leaves solver selection to the fixed worker configuration.
Jobs with no eligible worker wait. Previously queued selections lose eligibility
if the operator removes the backend. Install a suitable worker or cancel those
jobs. To enable training, register the prepared library and trusted checkpoint
IDs explicitly as described in [PartyMimic](partymimic.md).

## Failure and recovery

- Poll `GET /api/remote/v1/jobs` with the project user credential. Reuse the
  original idempotency key on submission retries. A browser connection is never
  a compute lease.
- A dropped claim response can be retried with the same private nonce until the
  first heartbeat. A lost lease keeps the slot occupied. Only resolve it after
  checking the original host as described in [recovery](remote-control.md).
- A normal stop signal interrupts the managed process group on POSIX. Use a
  scheduler cgroup or equivalent service manager to contain descendants after
  abrupt host or worker loss. POSIX is the target for training workers.
- The worker saves its final receipt locally before delivery. A retry resends
  the receipt first. A rejected, conflicting receipt remains in a private
  `.conflict` file for inspection. Stop the worker and investigate unexpected
  conflicts. Never paste a pending receipt into a ticket as it contains a lease.
- The controller verifies receipt size and digest on download. The default
  download limit is 128 MiB. Keep large outputs and policy weights on the
  private filesystem. Authorize each additional downloadable filename explicitly.
