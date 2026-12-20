"""Single-host durable queue. One write transaction owns each lifecycle transition."""

from __future__ import annotations

import hmac
import json
import secrets
import sqlite3
import time
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager

from hhtools.services._sqlite import initialize_sqlite_wal

from .auth import token_digest
from .models import (
    MAX_HANDOFF_BYTES,
    Claim,
    ClaimResult,
    Credential,
    Finish,
    Heartbeat,
    Identity,
    Job,
    Settings,
    Submission,
)


class QueueError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _schema(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS remote_jobs (
            id TEXT PRIMARY KEY, project TEXT NOT NULL, submitter TEXT NOT NULL,
            idem_key TEXT NOT NULL, request TEXT NOT NULL,
            kind TEXT NOT NULL, asset_id TEXT NOT NULL,
            worker_id TEXT, resource TEXT, lease_digest TEXT, lease_expires_at REAL,
            status TEXT NOT NULL, progress REAL NOT NULL DEFAULT 0, stage TEXT,
            metrics TEXT NOT NULL DEFAULT '{}',
            cancelled_by TEXT, resolved_by TEXT, receipt TEXT,
            created_at REAL NOT NULL, updated_at REAL NOT NULL,
            UNIQUE (project, idem_key)
        )""")
    if not any(col["name"] == "metrics" for col in db.execute("PRAGMA table_info(remote_jobs)")):
        db.execute("ALTER TABLE remote_jobs ADD COLUMN metrics TEXT NOT NULL DEFAULT '{}'")
    # One physical node can serve multiple projects. A stale lease keeps the slot.
    db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS remote_slots ON remote_jobs(worker_id, resource)
        WHERE status IN ('running', 'cancelling')""")
    db.execute("""
        CREATE INDEX IF NOT EXISTS remote_pending ON remote_jobs(project, status)""")


def _get(db: sqlite3.Connection, project: str, job_id: str) -> sqlite3.Row:
    row = db.execute(
        "SELECT * FROM remote_jobs WHERE project=? AND id=?", (project, job_id)
    ).fetchone()
    if row is None:
        raise QueueError(404, "unknown job")
    return row


def _view(row: sqlite3.Row) -> Job:
    receipt = json.loads(row["receipt"] or "{}")
    deadline = row["lease_expires_at"]
    # Expiry is a view over an existing reservation. No sweeper can accidentally
    # hand an uncertain execution to a second worker after a network partition.
    lost = deadline is not None and deadline <= time.time()
    return Job(
        **json.loads(row["request"]),
        id=row["id"],
        status="lost" if lost else row["status"],
        worker_id=row["worker_id"],
        resource=row["resource"],
        progress=row["progress"],
        stage=row["stage"],
        metrics=json.loads(row["metrics"]),
        lease_expires_at=deadline,
        cancel_requested=row["cancelled_by"] is not None,
        artifacts=receipt.get("artifacts", []),
        error_code=receipt.get("error_code"),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _leased(db: sqlite3.Connection, worker: Credential, job_id: str, token: str) -> sqlite3.Row:
    row = _get(db, worker.project, job_id)
    if (
        row["worker_id"] != worker.subject
        or row["resource"] not in worker.resources
        or not hmac.compare_digest(row["lease_digest"] or "", token_digest(token))
    ):
        raise QueueError(409, "invalid lease")
    return row


class Store:
    def __init__(self, settings: Settings):
        self.settings = settings
        path = settings.database
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        if not path.exists():
            path.touch(mode=0o600, exist_ok=True)
        initialize_sqlite_wal(self._connect, _schema)
        self._check_queued_contracts()

    def _check_queued_contracts(self) -> None:
        """A policy reload must not reinterpret pending work under a different schema."""
        with self._write() as db:
            rows = db.execute("SELECT * FROM remote_jobs WHERE status='queued'").fetchall()
            for row in rows:
                project = row["project"]
                if self.settings.projects is not None and project not in self.settings.projects:
                    continue
                policy = self.settings.policy(project)
                job = _view(row)
                if job.plugin_digest == policy.plugin_digest(job.kind) and (
                    not job.source
                    or self._linked(project, job, _view(_get(db, project, job.source.job_id)))
                ):
                    continue
                db.execute(
                    "UPDATE remote_jobs SET status='failed',receipt=?,updated_at=? WHERE id=?",
                    (json.dumps({"error_code": "CONTRACT_CHANGED"}), time.time(), job.id),
                )

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.settings.database, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def preflight(self, user: Identity, spec: Submission) -> Submission:
        from .capabilities import check_options

        policy = self.settings.policy(user.project)
        if not policy.allowed_assets(spec.kind, [spec.asset_id]):
            raise QueueError(403, "request outside project policy")
        if spec.kind == "retarget":
            if policy.backends and "backend" not in spec.options:
                options = {**spec.options, "backend": policy.backends[0]}
                spec = spec.model_copy(update={"options": options})
            if not policy.permits_solver(spec.options):
                raise QueueError(403, "solver outside project policy")
        try:
            check_options(policy, spec)
        except ValueError as exc:
            raise QueueError(422, str(exc)) from None
        if not spec.source and any(
            edge.consumer == spec.kind and edge.asset_id == spec.asset_id for edge in policy.links
        ):
            raise QueueError(422, "linked asset requires a parent receipt")
        if spec.source:
            if not 0 < spec.source.artifact.size_bytes <= MAX_HANDOFF_BYTES:
                raise QueueError(422, "invalid handoff size")
            parent = self.get(user, spec.source.job_id)
            if not self._linked(user.project, spec, parent):
                raise QueueError(403, "artifact handoff not authorized")
        return spec

    def _linked(self, project: str, spec: Submission, parent: Job) -> bool:
        policy = self.settings.policy(project)
        return bool(
            spec.source
            and parent.status == "succeeded"
            and parent.plugin_digest == policy.plugin_digest(parent.kind)
            and policy.allowed_assets(parent.kind, [parent.asset_id])
            and spec.source.artifact in parent.artifacts
            and any(
                link.producer == parent.kind
                and link.artifact == spec.source.artifact.id
                and link.consumer == spec.kind
                and link.asset_id == spec.asset_id
                for link in policy.links
            )
        )

    def submit(self, user: Identity, key: str, spec: Submission) -> Job:
        spec = self.preflight(user, spec)
        policy = self.settings.policy(user.project)
        data = spec.model_dump(exclude={"source"} if spec.source is None else set())
        if spec.kind in policy.plugins:
            data["plugin_digest"] = policy.plugins[spec.kind].digest()
        request = json.dumps(data, sort_keys=True, separators=(",", ":"))
        with self._write() as db:
            row = db.execute(
                "SELECT * FROM remote_jobs WHERE project=? AND idem_key=?", (user.project, key)
            ).fetchone()
            if row is not None:
                if row["request"] != request:
                    raise QueueError(409, "key bound to a different request")
                return _view(row)
            pending = db.execute(
                "SELECT COUNT(*) FROM remote_jobs WHERE project=? AND status='queued'",
                (user.project,),
            ).fetchone()[0]
            if pending >= policy.max_queued:
                raise QueueError(429, "project queue full")
            now = time.time()
            job_id = uuid.uuid4().hex
            db.execute(
                """INSERT INTO remote_jobs (
                    id, project, submitter, idem_key, request, kind, asset_id,
                    created_at, updated_at, status
                ) VALUES (?,?,?,?,?,?,?,?,?,'queued')""",
                (
                    job_id,
                    user.project,
                    user.subject,
                    key,
                    request,
                    spec.kind,
                    spec.asset_id,
                    now,
                    now,
                ),
            )
            return _view(_get(db, user.project, job_id))

    def list_jobs(self, user: Identity, limit: int, offset: int) -> list[Job]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM remote_jobs WHERE project=? ORDER BY rowid DESC LIMIT ? OFFSET ?",
                (user.project, limit, offset),
            )
            return [_view(row) for row in rows]

    def get(self, user: Identity, job_id: str) -> Job:
        with closing(self._connect()) as db:
            return _view(_get(db, user.project, job_id))

    def cancel(self, user: Identity, job_id: str) -> Job:
        with self._write() as db:
            row = _get(db, user.project, job_id)
            if row["status"] not in {"queued", "running"}:
                return _view(row)
            status = "cancelled" if row["status"] == "queued" else "cancelling"
            db.execute(
                "UPDATE remote_jobs SET cancelled_by=?, status=?, updated_at=? WHERE id=?",
                (user.subject, status, time.time(), job_id),
            )
            return _view(_get(db, user.project, job_id))

    def resolve(self, user: Identity, job_id: str) -> Job:
        with self._write() as db:
            row = _get(db, user.project, job_id)
            if row["resolved_by"] is not None:
                return _view(row)
            if _view(row).status != "lost":
                raise QueueError(409, "only a lost lease may be resolved")
            status = "cancelled" if row["cancelled_by"] else "failed"
            db.execute(
                """UPDATE remote_jobs SET resolved_by=?, status=?, updated_at=?,
                   lease_expires_at=NULL, lease_digest=NULL, receipt=? WHERE id=?""",
                (user.subject, status, time.time(), '{"error_code":"WORKER_LOST"}', job_id),
            )
            return _view(_get(db, user.project, job_id))

    def claim(self, worker: Credential, request: Claim) -> ClaimResult:
        slot = (worker.subject, request.resource)
        if request.worker_id != worker.subject or request.resource not in worker.resources:
            raise QueueError(403, "worker or resource not provisioned")
        policy = self.settings.policy(worker.project)
        pairs = {kind: policy.allowed_assets(kind, request.asset_ids) for kind in request.kinds}
        kinds = [kind for kind, allowed in pairs.items() if allowed]
        assets = set().union(*pairs.values())
        seconds = self.settings.lease_seconds
        empty = ClaimResult(job=None, lease_token=None, lease_seconds=seconds)
        if not kinds or not assets:
            return empty
        with self._write() as db:
            # Filtering two sets independently would allow forbidden cross-pairs.
            def eligible(row: sqlite3.Row) -> bool:
                if row["asset_id"] not in pairs.get(row["kind"], set()):
                    return False
                plugin = policy.plugins.get(row["kind"])
                data = json.loads(row["request"])
                pinned = data.pop("plugin_digest", None)
                if (
                    pinned != policy.plugin_digest(row["kind"])
                    or pinned != request.manifests.get(row["kind"])
                    or (plugin and not request.resource.startswith(plugin.resource + ":"))
                ):
                    return False
                if bool(data.get("source")) != (row["asset_id"] in request.accepts_sources):
                    return False
                if data.get("source"):
                    spec = Submission.model_validate(data)
                    parent = _view(_get(db, worker.project, data["source"]["job_id"]))
                    if not self._linked(worker.project, spec, parent):
                        return False
                if row["kind"] != "retarget":
                    return True
                options = data["options"]
                return policy.permits_solver(options) and (
                    request.backends is None
                    or "backend" not in options
                    or options["backend"] in request.backends
                )

            active_slot = db.execute(
                """SELECT * FROM remote_jobs WHERE worker_id=? AND resource=?
                   AND status IN ('running','cancelling')""",
                slot,
            ).fetchone()
            if active_slot:
                # A dropped response may be retried by the same requester before its
                # first heartbeat. Never disclose an existing lease to another claim.
                token = request.claim_token
                if (
                    token
                    and active_slot["project"] == worker.project
                    and active_slot["stage"] is None
                    and eligible(active_slot)
                    and hmac.compare_digest(active_slot["lease_digest"], token_digest(token))
                ):
                    return ClaimResult(
                        job=_view(active_slot), lease_token=token, lease_seconds=seconds
                    )
                return empty
            if policy.max_running is not None:
                active = db.execute(
                    """SELECT COUNT(*) FROM remote_jobs WHERE project=?
                       AND status IN ('running','cancelling')""",
                    (worker.project,),
                ).fetchone()[0]
                if active >= policy.max_running:
                    return empty

            # Only placeholder counts enter the SQL. Bound lists fit SQLite's 999 limit.
            rows = db.execute(
                f"""SELECT id, kind, asset_id, request FROM remote_jobs
                    WHERE project=? AND status='queued'
                    AND kind IN ({",".join("?" for _ in kinds)})
                    AND asset_id IN ({",".join("?" for _ in assets)})
                    ORDER BY rowid""",
                (worker.project, *kinds, *assets),
            )

            row = next((r for r in rows if eligible(r)), None)
            rows.close()
            if row is None:
                return empty
            now = time.time()
            token = request.claim_token or secrets.token_urlsafe(32)
            db.execute(
                """UPDATE remote_jobs SET status='running', worker_id=?, resource=?,
                   lease_digest=?, lease_expires_at=?, updated_at=? WHERE id=?""",
                (*slot, token_digest(token), now + seconds, now, row["id"]),
            )
            job = _view(_get(db, worker.project, row["id"]))
            return ClaimResult(job=job, lease_token=token, lease_seconds=seconds)

    def heartbeat(self, worker: Credential, job_id: str, request: Heartbeat) -> Job:
        with self._write() as db:
            row = _leased(db, worker, job_id, request.lease_token)
            if row["lease_expires_at"] is None:
                raise QueueError(409, "lease has ended")
            now = time.time()
            db.execute(
                """UPDATE remote_jobs SET progress=MAX(progress,?),
                   stage=COALESCE(?,stage,'running'),
                   metrics=COALESCE(?,metrics), lease_expires_at=?, updated_at=? WHERE id=?""",
                (
                    request.progress or 0,
                    request.stage,
                    json.dumps(request.metrics) if request.metrics is not None else None,
                    now + self.settings.lease_seconds,
                    now,
                    job_id,
                ),
            )
            return _view(_get(db, worker.project, job_id))

    def finish(self, worker: Credential, job_id: str, request: Finish) -> Job:
        receipt = request.model_dump_json(exclude={"lease_token"})
        with self._write() as db:
            row = _leased(db, worker, job_id, request.lease_token)
            if row["receipt"] is not None:
                if row["receipt"] != receipt:
                    raise QueueError(409, "different receipt already recorded")
                return _view(row)
            # A committed cancellation wins the race with the final heartbeat.
            # Keep the exact receipt for idempotent delivery and operator inspection.
            status = "cancelled" if row["cancelled_by"] else request.status
            progress = 1 if status == "succeeded" else row["progress"]
            db.execute(
                """UPDATE remote_jobs SET status=?, receipt=?, progress=?,
                   lease_expires_at=NULL, updated_at=? WHERE id=?""",
                (status, receipt, progress, time.time(), job_id),
            )
            return _view(_get(db, worker.project, job_id))
