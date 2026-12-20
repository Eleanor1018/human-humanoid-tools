# Research workspace architecture

[Run a workspace](remote.md) · [Solver SDK](solver-plugins.md) · [Task SDK](task-plugins.md)

The stable flat pipeline at `b2b6569` remains the reference. The local desktop,
WebUI and Agent keep their existing trust boundaries. A separate service exposes a
small, project-scoped API to the browser. A supported deployment uses a single
controller, its own local SQLite database and private shared artifact storage.

```text
clients ── HTTPS ──► workspace ──► durable jobs + hashed receipts
    └──── WebRTC ──► MuJoCo or dedicated WebUI      ▲
                                         claim / renew / finish
                                                 │
                              assigned CPU or GPU worker
                                    ├── built-in solver CLI
                                    ├── installed solver plugin
                                    └── isolated trainer or evaluator
```

## Ownership

1. A solver owns numerical state. The solver SDK separates complete clips from
   causal sessions. Existing FRAX and Newton flat paths stay intact. A future HOI
   or HSI solver can own scene constraints without adding fields to flat jobs.
2. A project owns its catalog and jobs. A browser chooses asset IDs and constrained
   options. Executable paths, Python environments, MJCF and storage live in operator
   configuration. Closing the browser never cancels a job.
3. A worker runs one authorized slot at a time. Workers pull jobs and renew leases.
   A host lock complements upstream resource reservations. An expired lease remains
   blocked until its original worker responds or a human verifies that it stopped.
4. A viewer owns a short-lived media session. Reliable HTTP carries task state and
   signaling. WebRTC carries video and view controls. Losing the media session
   releases the renderer and leaves computation alone.
5. PartyMimic is a separate runtime. Preparation maps named joints and converts
   quaternion conventions at the boundary. Training and evaluation return versioned
   job receipts and content digests. Checkpoints remain project private.
6. Operators install reviewed Python distributions. Solver discovery and task
   discovery use separate entry point groups. Registration confers no remote
   permission. Installed code is trusted and must run under an appropriate OS identity.

## Choices

- [PyPA entry points](https://packaging.python.org/en/latest/guides/creating-and-discovering-plugins/)
  provide discovery. The SDK keeps solver objects independent of transport.
- Reuse FastAPI, the repository's SQLite WAL helper and advisory locks. Adopt the
  submit-and-disconnect pattern of [Ray Jobs](https://docs.ray.io/en/latest/cluster/running-applications/job-submission/index.html).
  This small control service does not replace a cluster scheduler. Assign a GPU
  externally before starting the worker.
- [HTTPX](https://www.python-httpx.org/advanced/clients/) provides pooled outbound
  connections. [aiortc](https://aiortc.readthedocs.io/en/latest/examples.html)
  handles ICE, DTLS, media and data channels. No private media protocol.
- Reuse the existing React controls, locale conventions, typography and palette.
  The classic local application and the remote console build into separate
  package directories. A second Vite entry point keeps the local assets stable.
- [Agent tools](workspace-plugins.md) use the same authenticated API and artifact
  receipts as human operators. Manifests carry no worker secrets. The optional
  [application viewer](webrtc.md) grants the WebUI account's full access and
  requires an isolated instance for each trusted project.
- Retain the [PartyMimic](https://github.com/Roboparty/PartyMimic) training CLI and
  native resume format. A task plugin builds an argv and names its outputs.
  An executor owns process groups, cancellation, heartbeats and receipts.

## Scope

One controller serves a trusted research group behind TLS. The service is not a
sandbox for anonymous uploads, arbitrary shell access or physical robot control.
The training task runs one policy per submitted library. A new worker never
takes over a live process. Training restart requires a trusted compatible
checkpoint. Production fleet scheduling, identity federation and real robot
safety interlocks are separate deployment concerns.
