"""An outbound-only worker for one administrator-assigned CPU or GPU slot."""

from __future__ import annotations

import json
import logging
import os
import secrets
import signal
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal, Self
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from hhtools.services.runtime_lease import try_advisory_exclusive_lock

from .artifacts import directory, snapshot
from .executor import Lease, execute
from .models import (
    MAX_HANDOFF_BYTES,
    Claim,
    ClaimResult,
    Finish,
    Heartbeat,
    Job,
    Kind,
    Name,
    Resource,
    WorkerIdentity,
)
from .paths import AbsolutePath
from .slots import Allocation, admit, available, has_space
from .tasks import TaskContext, resolve_task, task_manifest

log = logging.getLogger(__name__)


class Binding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assets: dict[Name, AbsolutePath] = Field(default_factory=dict, max_length=512)
    handoff: dict[Name, Literal["file", "library"]] = Field(default_factory=dict)
    settings: dict[str, Any] = Field(default_factory=dict)


class WorkerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    server: str
    token_file: AbsolutePath
    project: Name
    worker_id: Name
    resource: Resource
    tasks: dict[Kind, Binding] = Field(min_length=1, max_length=64)
    artifact_root: AbsolutePath
    state_dir: AbsolutePath
    allocation: Allocation | None = None
    min_free_bytes: int = Field(default=2**30, ge=0)
    timeout_seconds: int = Field(default=86400, ge=1)
    poll_seconds: float = Field(default=3, ge=0.2, le=300)

    @model_validator(mode="after")
    def validate_target(self) -> Self:
        url = urlsplit(self.server)
        if (
            not url.hostname
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
            or url.port == 0
            or "\\" in self.server
            or any(c.isspace() for c in self.server)
        ):
            raise ValueError("invalid controller URL")
        local = url.hostname in {"127.0.0.1", "::1"}
        if url.scheme != "https" and not (local and url.scheme == "http"):
            raise ValueError("workers require HTTPS outside loopback")
        gpu = self.resource.startswith("gpu:")
        if gpu != (self.allocation is not None):
            raise ValueError("a GPU worker must pin its assigned GPU UUID")
        if gpu and "prepare" in self.tasks:
            raise ValueError("prepare requires a CPU slot")
        if not gpu and {"train", "evaluate"}.intersection(self.tasks):
            raise ValueError("PartyMimic training and evaluation require a GPU allocation")
        for binding in self.tasks.values():
            if binding.handoff.keys() & binding.assets.keys():
                raise ValueError("handoff and local asset IDs must be distinct")
            if not 1 <= len(binding.assets) + len(binding.handoff) <= 512:
                raise ValueError("expected 1 to 512 assets per task")
        return self

    @property
    def slot(self) -> str:
        return self.allocation.gpu_uuid if self.allocation else self.resource.replace(":", "-")


def export_manifests(names: list[str], worker: Path | None) -> dict[str, Any]:
    bindings = json.loads(worker.read_text())["tasks"] if worker else {}
    plugins = {}
    for name in names:
        task = resolve_task(TypeAdapter(Kind).validate_python(name))
        settings = bindings[name].get("settings", {}) if worker else {}
        plugins[name] = task_manifest(task, settings).model_dump()
    return plugins


class Worker:
    def __init__(self, config: WorkerConfig, client: httpx.Client):
        self.shutdown = threading.Event()
        self.config = config
        self.client = client
        self.pending = config.state_dir / f"{config.slot}.pending"
        self.tasks = {kind: resolve_task(kind) for kind in config.tasks}
        self._manifests = {}
        for kind, task in self.tasks.items():
            if hasattr(task, "manifest"):
                manifest = task_manifest(task, config.tasks[kind].settings)
                if not config.resource.startswith(manifest.resource + ":"):
                    raise ValueError("task requires a different resource")
                self._manifests[kind] = manifest
        self._next = 0
        self._backends = None
        if "retarget" in config.tasks:
            from .motions import configured_backends

            self._backends = configured_backends(config.tasks["retarget"].settings)

    def identify(self) -> None:
        cfg = self.config
        identity = WorkerIdentity.model_validate(
            self.client.get("worker/me").raise_for_status().json()
        )
        if (
            identity.project != cfg.project
            or identity.subject != cfg.worker_id
            or cfg.resource not in identity.resources
        ):
            raise ValueError("worker identity does not match its configuration")

    def _claim(self) -> ClaimResult | None:
        cfg = self.config
        kinds = list(self.tasks)
        for _ in kinds:
            kind = kinds[self._next]
            self._next = (self._next + 1) % len(kinds)
            req = Claim(
                claim_token=secrets.token_urlsafe(32),
                backends=self._backends if kind == "retarget" else None,
                worker_id=cfg.worker_id,
                resource=cfg.resource,
                kinds=[kind],
                accepts_sources=list(cfg.tasks[kind].handoff),
                asset_ids=[*cfg.tasks[kind].assets, *cfg.tasks[kind].handoff],
                manifests={kind: self._manifests[kind].digest()} if kind in self._manifests else {},
            )
            try:
                response = self.client.post("worker/claim", json=req.model_dump())
            except httpx.TransportError:
                # Retry the same unstarted claim only. A new nonce cannot take it over.
                response = self.client.post("worker/claim", json=req.model_dump())
            result = ClaimResult.model_validate(response.raise_for_status().json())
            if result.job:
                return result
        return None

    def _execute(self, job: Job, token: str, seconds: int) -> Finish:
        cfg = self.config
        from .capabilities import valid_plugin_options

        binding = cfg.tasks[job.kind]
        manifest = self._manifests.get(job.kind)
        if job.plugin_digest != (manifest.digest() if manifest else None) or (
            manifest and not valid_plugin_options(manifest, job.options)
        ):
            return Finish(lease_token=token, status="failed", error_code="PLUGIN_MISMATCH")
        folder = directory(cfg.artifact_root, cfg.project, job.id)
        folder.mkdir(mode=0o700, parents=True, exist_ok=False)
        context = TaskContext(
            folder if job.source else binding.assets[job.asset_id],
            folder,
            job.options,
            binding.settings,
            cfg.resource,
        )

        def renew(body: Heartbeat) -> Job:
            response = self.client.post(f"worker/{job.id}/heartbeat", json=body.model_dump())
            return Job.model_validate(response.raise_for_status().json())

        def ready() -> bool:
            return has_space(cfg.artifact_root, cfg.min_free_bytes) and (
                cfg.allocation is None or available(cfg.allocation, cfg.resource.split(":")[1])
            )

        def prepare(ctx: TaskContext):
            if job.source:
                # Stage exactly the verified bytes, inside the lease, before invoking code.
                source = directory(cfg.artifact_root, cfg.project, job.source.job_id)
                artifact = job.source.artifact
                if not artifact.id.endswith(".npz") or not has_space(
                    cfg.artifact_root, cfg.min_free_bytes + artifact.size_bytes
                ):
                    raise ValueError("invalid handoff or insufficient storage")
                data = snapshot(source, artifact, MAX_HANDOFF_BYTES)
                incoming = folder / "incoming"
                incoming.mkdir(mode=0o700)
                path = incoming / artifact.id
                with path.open("xb") as stream:
                    stream.write(data)
                del data
                mode = binding.handoff[job.asset_id]
                ctx = TaskContext(
                    path if mode == "file" else incoming,
                    folder,
                    job.options,
                    binding.settings,
                    cfg.resource,
                )
            return self.tasks[job.kind](ctx)

        return execute(
            prepare,
            context,
            Lease(token, seconds, renew, self.shutdown),
            device=cfg.allocation.gpu_uuid if cfg.allocation else "",
            timeout=cfg.timeout_seconds,
            ready=ready,
        )

    def _finish(self) -> None:
        # Retry a durable, idempotent receipt before ever accepting another assignment.
        data = self.pending.read_bytes()
        envelope = _Receipt.model_validate_json(data)
        if (envelope.project, envelope.worker_id, envelope.server) != (
            self.config.project,
            self.config.worker_id,
            self.config.server,
        ):
            raise ValueError("pending receipt belongs to a different worker")
        response = self.client.post(
            f"worker/{envelope.job_id}/finish", json=envelope.result.model_dump()
        )
        if response.status_code == 409:
            # Retain disputed receipts rather than overwriting them or retrying forever.
            retired = self.pending.with_suffix(f".{envelope.job_id}.conflict")
            self.pending.rename(retired)
            log.error("Lease conflict for %s. Inspect the archived receipt.", envelope.job_id)
            return
        job = Job.model_validate(response.raise_for_status().json())
        cancelled = job.cancel_requested and job.status == "cancelled"
        if job.id != envelope.job_id or (not cancelled and job.status != envelope.result.status):
            raise ValueError("unexpected receipt response")
        self.pending.unlink()
        log.info("Job %s %s", job.id, job.status)

    def once(self) -> bool:
        cfg = self.config
        cfg.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        with try_advisory_exclusive_lock(cfg.state_dir / f"{cfg.slot}.lock") as acquired:
            if not acquired:
                return False
            if self.pending.exists():
                self._finish()
                return True
            if self.shutdown.is_set() or not admit(
                cfg.artifact_root, cfg.min_free_bytes, cfg.resource, cfg.allocation
            ):
                return False
            claim = self._claim()
            if claim is None or claim.job is None or claim.lease_token is None:
                return False
            job, token = claim.job, claim.lease_token
            if job.resource != cfg.resource or job.worker_id != cfg.worker_id:
                raise ValueError("wrong claim owner")
            try:
                result = self._execute(job, token, claim.lease_seconds)
            except (ValueError, OSError, KeyError):
                result = Finish(lease_token=token, status="failed", error_code="SETUP_FAILED")
            receipt = _Receipt(
                project=cfg.project,
                worker_id=cfg.worker_id,
                server=cfg.server,
                job_id=job.id,
                result=result,
            )
            with tempfile.NamedTemporaryFile(
                dir=cfg.state_dir, prefix=f"{cfg.slot}.", suffix=".tmp", delete=False
            ) as f:
                f.write(receipt.model_dump_json().encode())
                f.flush()
                os.fsync(f.fileno())
            os.replace(f.name, self.pending)
            self._finish()
            return True


class _Receipt(BaseModel):
    project: Name
    worker_id: Name
    server: str
    job_id: Name
    result: Finish


@contextmanager
def _shutdown_on_signal(stop: threading.Event) -> Iterator[None]:
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        for sig in previous:
            signal.signal(sig, lambda *_: stop.set())
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def run(config: WorkerConfig, *, once: bool = False) -> None:
    """The token file lives outside shared storage and is never passed to a child."""
    if not config.artifact_root.is_dir():
        raise ValueError("mount the artifact root before starting a worker")
    if config.token_file.is_symlink() or not config.token_file.is_file():
        raise ValueError("expected a regular token file")
    if os.name == "posix" and config.token_file.stat().st_mode & 0o077:
        raise ValueError("worker token file must be private")
    token = config.token_file.read_text(encoding="ascii").strip()
    url = config.server.rstrip("/") + "/api/remote/v1/"
    with httpx.Client(
        base_url=url,
        headers={"Authorization": f"Bearer {token}"},
        follow_redirects=False,
        trust_env=False,
        timeout=8,
    ) as client:
        worker = Worker(config, client)
        with _shutdown_on_signal(worker.shutdown):
            _poll(worker, once)


def _poll(worker: Worker, once: bool) -> None:
    identified = False
    while not worker.shutdown.is_set():
        try:
            if not identified:
                worker.identify()
                identified = True
            handled = worker.once()
        except httpx.HTTPError as exc:
            if once or isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < 500:
                raise
            log.warning("Controller unavailable (%s), retrying", type(exc).__name__)
            handled = False
        if once:
            return
        if not handled:
            worker.shutdown.wait(worker.config.poll_seconds)
