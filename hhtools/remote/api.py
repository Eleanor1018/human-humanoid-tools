"""Dedicated control-plane HTTP API. Never mounted on the local WebUI."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .auth import require_user, require_worker
from .models import (
    Claim,
    ClaimResult,
    Credential,
    Finish,
    Heartbeat,
    Identity,
    Job,
    JobList,
    Name,
    Resolution,
    Settings,
    Submission,
    WorkerIdentity,
)
from .store import QueueError, Store

PREFIX = "/api/remote/v1"
User = Annotated[Identity, Depends(require_user)]
Worker = Annotated[Credential, Depends(require_worker)]
_CONTROL_MAX_BYTES = 128 * 1024


class _ControlMiddleware:
    """Bound JSON reads, including chunked bodies. Don't cache leases or job details."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith(PREFIX + "/"):
            await self.app(scope, receive, send)
            return
        size = 0

        async def bounded() -> Message:
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > _CONTROL_MAX_BYTES:
                raise HTTPException(413, "control message too large")
            return message

        async def private(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                headers["X-Content-Type-Options"] = "nosniff"
            await send(message)

        await self.app(scope, bounded, private)


def create_app(settings: Settings) -> FastAPI:
    """Build an isolated remote API. Callers can mount their own same-origin UI last."""
    app = FastAPI(title="HHTools Remote", docs_url=None, redoc_url=None, openapi_url=None)
    from .capabilities import validate_links

    for policy in (settings.projects or {}).values():
        validate_links(policy)
    store = Store(settings)
    app.state.remote_settings = settings
    app.state.remote_store = store
    app.add_middleware(_ControlMiddleware)
    router = APIRouter(prefix=PREFIX)

    @app.exception_handler(QueueError)
    async def queue_error(_request: Request, exc: QueueError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        # FastAPI's default error includes untrusted input, possibly a lease token.
        return JSONResponse({"detail": "invalid control request"}, status_code=422)

    @router.get("/me")
    def me(user: User) -> Identity:
        return user

    @router.get("/worker/me")
    def worker_me(worker: Worker) -> WorkerIdentity:
        return WorkerIdentity(
            subject=worker.subject, project=worker.project, resources=worker.resources
        )

    @router.get("/capabilities")
    def capabilities(user: User) -> dict:
        """List only project-visible tasks, schemas and selectable data flows."""
        from .capabilities import describe

        return describe(settings.policy(user.project))

    @router.post("/preflight")
    def preflight(user: User, spec: Submission) -> Submission:
        """Validate an action without reserving a worker or writing a job."""
        return store.preflight(user, spec)

    @router.post("/jobs", status_code=202)
    def submit(
        request: Request,
        user: User,
        spec: Submission,
        idempotency_key: Annotated[str, Header(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:~-]{0,127}$")],
    ) -> Job:
        if len(request.headers.getlist("idempotency-key")) != 1:
            raise HTTPException(400, "exactly one idempotency key required")
        return store.submit(user, idempotency_key, spec)

    @router.get("/jobs")
    def jobs(
        user: User,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
    ) -> JobList:
        return JobList(jobs=store.list_jobs(user, limit, offset))

    @router.get("/jobs/{job_id}")
    def job(user: User, job_id: Name) -> Job:
        return store.get(user, job_id)

    @router.post("/jobs/{job_id}/cancel")
    def cancel(user: User, job_id: Name) -> Job:
        return store.cancel(user, job_id)

    @router.post("/jobs/{job_id}/resolve")
    def resolve(user: User, job_id: Name, confirmation: Resolution) -> Job:
        """After independent confirmation that a lost execution has stopped, retire it."""
        return store.resolve(user, job_id)

    @router.post("/worker/claim")
    def claim(worker: Worker, request: Claim) -> ClaimResult:
        return store.claim(worker, request)

    @router.post("/worker/{job_id}/heartbeat")
    def heartbeat(worker: Worker, job_id: Name, request: Heartbeat) -> Job:
        return store.heartbeat(worker, job_id, request)

    @router.post("/worker/{job_id}/finish")
    def finish(worker: Worker, job_id: Name, request: Finish) -> Job:
        return store.finish(worker, job_id, request)

    app.include_router(router)
    return app


__all__ = ["PREFIX", "Settings", "create_app", "require_user", "require_worker"]
