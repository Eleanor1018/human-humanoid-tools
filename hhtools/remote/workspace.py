"""Compose the remote API, verified artifact delivery, independent UI and optional RTC."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .api import PREFIX, User, create_app
from .artifacts import directory, snapshot
from .auth import require_user_credential
from .models import Credential, Identity, Kind, Name, ProjectPolicy, Settings
from .paths import AbsolutePath

_STATIC = Path(__file__).resolve().parent / "static"
_DEFAULT_DOWNLOADS = [
    "motion.npz",
    "summary.json",
    "train_log.csv",
    "manifest.json",
    "input.npz",
    "evaluation.json",
    "replay.npz",
]


class Project(ProjectPolicy):
    tasks: dict[Kind, list[Name]]
    replay_xml: AbsolutePath | None = None
    downloads: list[Name] = Field(default_factory=_DEFAULT_DOWNLOADS.copy)


class Replay(BaseModel):
    model_config = ConfigDict(extra="forbid")
    projects: list[Name] = Field(min_length=1)
    xml: AbsolutePath | None = None
    trajectory: AbsolutePath | None = None


class Instance(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project: Name
    port: int = Field(ge=1024, le=65535)
    channel: Literal["chromium", "chrome"] = "chromium"


class Streaming(BaseModel):
    applications: dict[Name, Instance] = Field(default_factory=dict)

    model_config = ConfigDict(extra="forbid")
    scenes: dict[Name, Replay] = Field(default_factory=dict)
    ice_servers: list[dict[str, Any]] = Field(default_factory=list, repr=False)
    max_sessions: int = Field(default=2, ge=1, le=64)


class Workspace(Settings):
    artifact_root: AbsolutePath
    projects: dict[Name, Project]
    rtc: Streaming | None = None
    max_download_bytes: int = Field(default=128 * 1024**2, ge=1, le=512 * 1024**2)


def _owner(user: Annotated[Credential, Depends(require_user_credential)]) -> tuple[str, int]:
    return f"{user.project}:{user.subject}", user.expires_at


def build_app(settings: Workspace) -> FastAPI:
    if not settings.artifact_root.is_dir():
        raise ValueError("mount the artifact root before starting the workspace")
    app = create_app(settings)
    store = app.state.remote_store

    @app.get(PREFIX + "/catalog")
    def catalog(user: User) -> dict[str, Any]:
        policy = settings.projects[user.project]
        return {
            **user.model_dump(),
            "rtc": settings.rtc is not None,
            **(
                {
                    "applications": [
                        name
                        for name, spec in settings.rtc.applications.items()
                        if spec.project == user.project
                    ]
                }
                if settings.rtc and settings.rtc.applications
                else {}
            ),
            "replay": settings.rtc is not None and policy.replay_xml is not None,
            "downloads": policy.downloads,
            "backends": policy.backends,
            # Native and browser forms can submit only stand-alone assets.
            # MCP discovers receipt-bound inputs separately via /capabilities.
            "tasks": [
                {"kind": kind, "assets": sorted(allowed)}
                for kind, assets in policy.tasks.items()
                if (allowed := policy.allowed_assets(kind, assets) - policy.linked_assets(kind))
            ],
        }

    def verified(user: Identity, job_id: str, name: str, limit: int) -> bytes:
        job = store.get(user, job_id)
        match = next((a for a in job.artifacts if a.id == name), None)
        if job.status != "succeeded" or not match:
            raise HTTPException(404, "artifact unavailable")
        if match.size_bytes > limit:
            raise HTTPException(413, "artifact exceeds preview or download limit")
        try:
            return snapshot(directory(settings.artifact_root, user.project, job.id), match, limit)
        except (OSError, ValueError):
            raise HTTPException(409, "artifact unavailable or changed") from None

    @app.get(PREFIX + "/jobs/{job_id}/artifacts/{name}")
    def download(user: User, job_id: Name, name: Name) -> Response:
        if name not in settings.projects[user.project].downloads:
            raise HTTPException(404, "artifact unavailable")
        data = verified(user, job_id, name, settings.max_download_bytes)
        return Response(
            data,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="{name}"',
            },
        )

    if settings.rtc:
        from hhtools.rtc import Scene, create_rtc_router

        def resolve(owner: str, scene_id: str) -> Scene | None:
            if not scene_id.startswith("job-"):
                return None
            project, _, subject = owner.partition(":")
            xml = settings.projects[project].replay_xml
            if xml is None:
                return None
            who = Identity(project=project, subject=subject)
            data = verified(who, scene_id[4:], "motion.npz", 128 * 1024**2)
            return Scene(xml=xml, trajectory=data, projects=(project,))

        from hhtools.rtc.application import Application

        apps = settings.rtc.applications
        if (
            any(a.project not in settings.projects for a in apps.values())
            or len({a.port for a in apps.values()}) != len(apps)
            or any(len(name) > 124 for name in apps)
        ):
            raise ValueError("each application needs one unique port and one known project")
        scenes = {}
        for name, spec in settings.rtc.scenes.items():
            if name.startswith("job-") or set(spec.projects).difference(settings.projects):
                raise ValueError("invalid scene or unknown project")
            scenes[name] = Scene(spec.xml, spec.trajectory, tuple(spec.projects))
        app.include_router(
            create_rtc_router(
                scenes=scenes,
                applications={
                    name: Application(**spec.model_dump()) for name, spec in apps.items()
                },
                authorize=_owner,
                resolve_scene=resolve,
                ice_servers=settings.rtc.ice_servers,
                max_sessions=settings.rtc.max_sessions,
            ),
            prefix=PREFIX + "/rtc",
        )

    @app.get("/")
    def home() -> FileResponse:
        return FileResponse(
            _STATIC / "remote.html",
            headers={
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": (
                    "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                    "object-src 'none'; style-src 'self' 'unsafe-inline'; media-src 'self' blob:"
                ),
            },
        )

    @app.get("/hhtools-robot.svg")
    def logo() -> FileResponse:
        return FileResponse(_STATIC.parents[1] / "web" / "static" / "hhtools-robot.svg")

    for name in ("assets", "icons"):
        app.mount(f"/{name}", StaticFiles(directory=_STATIC / name))
    return app
