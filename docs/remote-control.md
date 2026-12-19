# Remote jobs and resource leases

A laptop or phone submits a job to an independent HTTP service. A worker on an
assigned machine claims it. Once a submission is accepted, the browser can close.
Reopening the workspace or switching devices only requires a valid user credential
for the same project. WebRTC sessions and job lifetimes are independent.

See the [deployment walkthrough](remote.md) for complete controller and worker configuration.
The [architecture](infra-architecture.md) describes the full workspace.
`hhtools.remote.api.create_app(settings)` builds just the remote control API.
The existing local WebUI, desktop and Agent start separately with their original
access checks.

## Deployment boundary

Use one controller with private, persistent **local** storage for SQLite and
its WAL files. The controller uses the existing HHTools WAL initializer.
Submissions, claims and lease transitions take a short
[SQLite write transaction](https://sqlite.org/lang_transaction.html).
Keep shared artifacts on separate, project-private storage accessible to the
assigned workers. Give each physical node a stable, unique worker subject.
All projects on the same physical node should use that same subject.

Install the remote dependencies with `uv sync --extra remote`. Start the
integrated service with `uv run --extra remote hhtools remote serve workspace.json`.
It listens on loopback by default. For remote use, serve the console and the
API through the same private HTTPS origin. Preserve the Authorization header,
disable request body logging and avoid caching authenticated responses. Keep
the legacy local-only services off that origin. An upstream scheduler or
operator must allocate CPU and GPU resources before workers start.

## Provisioning

The controller reads `Settings` at startup. The following Python constructs a
minimal configuration for the API alone. In production, provision independent
random secrets through your existing secret manager. This example leaves the
secrets in process memory for a local smoke test.

```python
from pathlib import Path
import secrets
import time

from hhtools.remote.api import Settings, create_app
from hhtools.remote.auth import token_digest

user = secrets.token_urlsafe(32)
worker = secrets.token_urlsafe(32)
now = int(time.time())
settings = Settings(
    database=Path("private/queue.sqlite"),
    lease_seconds=60,
    projects={
        "demo": {
            "tasks": {"prepare": ["motion-01"], "train": ["library-01"]},
            "max_queued": 32,
            "max_running": 2,
        },
    },
    credentials=[
        dict(role="user", subject="researcher", project="demo",
             token_sha256=token_digest(user), expires_at=now + 3600),
        dict(role="worker", subject="node-01", project="demo",
             token_sha256=token_digest(worker), expires_at=now + 86400,
             resources=["cpu:0", "gpu:0"]),
    ],
)
app = create_app(settings)
```

The service uses [FastAPI HTTPBearer](https://github.com/fastapi/fastapi/blob/master/fastapi/security/http.py)
and checks a SHA-256 digest, role and expiry on each request. Use the
`Authorization: Bearer …` header. Query strings and cookies do not authenticate
requests. Tokens must have 32–256 URL-safe characters using letters, digits,
underscore or hyphen. Use at least 32 random bytes before encoding. The maximum
remaining life at configuration load is 24 hours for a user and 30 days for a
worker. Expiries are Unix seconds. Rotate by adding an overlapping credential
with the same project, subject, role and resource slots, reloading the service,
switching clients, then removing the old digest and reloading again. Plan a
short interruption within the lease period or drain the workers before a restart.

The credential selects the project. All user identities in a project share
job visibility, cancellation and manual resolution rights. Workers only see
jobs they claim. For additional FastAPI routes use `Depends(require_user)` from
`hhtools.remote.api`, then scope lookups with
`request.app.state.remote_store.get(user, job_id)`. Never derive a project
from a caller-supplied filename or project parameter.

When `projects` is provided every credential must refer to a listed project.
The optional `kinds`, `asset_ids` and `tasks` filters are cumulative.
`tasks` maps each allowed kind to its own asset IDs. A missing key in that map
denies the kind. An empty list allows nothing. The API rechecks these rules on
claim, including for jobs queued before a configuration change. With no policy,
the worker's registered assets and task implementations remain the execution
boundary. The default queue limit is 1,024 pending jobs per project. Set
`max_running` to cap active leases across that project, including uncertain ones.

## Wire protocol

Every path below is relative to `/api/remote/v1`. The service accepts JSON
control messages up to 128 KiB. There is no shell, executable, path or upload
field in a submission. The controller bounds options to 8 KiB and six levels.
Use identifier strings, finite numbers, booleans, null, lists and objects.
The selected task validates its own option names, types and limits again.

| Method and path | Credential | Result |
| --- | --- | --- |
| GET `/me` | User | Project and subject |
| POST `/jobs` | User | Job snapshot, HTTP 202 |
| GET `/jobs?limit=50&offset=0` | User | Newest jobs first, up to 100 per page |
| GET `/jobs/{id}` | User | Current snapshot and artifact receipts |
| POST `/jobs/{id}/cancel` | User | Updated or already terminal job |
| POST `/jobs/{id}/resolve` | User | Retire a verified stopped, lost execution |
| GET `/worker/me` | Worker | Project, subject and configured resource slots |
| POST `/worker/claim` | Worker | One job and a private lease token, or nulls |
| POST `/worker/{id}/heartbeat` | Worker | Refreshed job with cancellation state |
| POST `/worker/{id}/finish` | Worker | Committed terminal job |

For submission generate an `Idempotency-Key` header per intended execution.
Retry a lost response with the original key and body. The same project and
canonical payload yield the same job across restarts. Reusing that key for
different inputs returns 409. A full queue returns 429. A job in another
project returns 404.

```json
{"kind":"train","asset_id":"library-01","options":{"iterations":1500,"seed":0}}
```

The worker advertises one assigned slot and the kinds and assets it can handle.
A claim accepts up to 64 kinds and 512 asset IDs. A worker offering different
libraries for different tasks should make one request per kind.

```json
{"worker_id":"node-01","resource":"gpu:0","kinds":["train"],"asset_ids":["library-01"]}
```

An accepted claim returns `job`, `lease_token` and `lease_seconds`. Keep the
token private to that execution. Only its digest is stored. The queue selects
the oldest eligible submission. A unique database index holds one execution
per worker and slot across projects. A second worker cannot claim the same job.
Slot IDs identify granted capacity. They do not grant permission to use an
otherwise idle GPU.

Renew well before expiry with the original job ID and token. Progress is a
monotonic fraction. Each metrics object replaces the previous snapshot and
contains at most 12 finite numbers. Omitting metrics preserves the last snapshot.
Keep long histories in a registered artifact like `train_log.csv`.

```json
{"lease_token":"<private lease>","stage":"executing","progress":0.25,"metrics":{"iteration":375,"ep_ret_norm":0.71}}
```

Finish with the same token and `status` of `succeeded`, `failed` or `cancelled`.
An optional `error_code` names a failure. Each of up to 64 artifact descriptors
contains a leaf `id`, lowercase `sha256` and `size_bytes`. Verification of the
actual bytes belongs to the artifact reader. Repeating the same finish is safe.
Changing a committed receipt returns 409.

## Recovery

- Cancelling a queued job ends it immediately. A running job keeps its slot
  and reports `cancelling` until its worker ends the execution and sends a receipt.
- A missed deadline exposes `lost` while holding both the job and slot. The
  original worker may still renew or finish using its original token. A controller
  restart reads the same durable reservation.
- For a lost execution, inspect the original host, process group and external
  allocation. Preserve the working directory and any completed outputs. If
  execution may still be active, leave the reservation in place.
- Once independently confirmed stopped, send `{"confirmed_stopped":true}` to
  `POST /jobs/{id}/resolve`. The controller rechecks expiry inside the transaction,
  records who resolved it, invalidates the old lease and marks the job failed or
  cancelled. This request cannot stop a process on the host.
- A new attempt needs a new idempotency key. For a compatible trusted checkpoint
  see [PartyMimic resume](partymimic.md). No background sweeper redispatches
  uncertain work.

Run `uv run pytest -q tests/test_remote_control.py` to verify separate roles,
project isolation, policy changes, simultaneous controllers, reconnects, lease
recovery, progress and immutable terminal receipts.
