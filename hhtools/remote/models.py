"""Remote configuration and wire contracts. No command line or server path is a job."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")]
Kind = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
Resource = Annotated[str, Field(pattern=r"^(cpu|gpu):(0|[1-9][0-9]{0,4})$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Progress = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Metrics = Annotated[dict[Name, Annotated[float, Field(allow_inf_nan=False)]], Field(max_length=12)]
LeaseToken = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{43}$")]
Status = Literal["queued", "running", "cancelling", "lost", "succeeded", "failed", "cancelled"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


class Identity(_Model):
    project: Name
    subject: Name


class WorkerIdentity(Identity):
    resources: list[Resource]


class Credential(Identity):
    role: Literal["user", "worker"]
    token_sha256: Digest = Field(repr=False)
    expires_at: int = Field(gt=0)
    resources: list[Resource] = Field(default_factory=list, max_length=256)

    @model_validator(mode="after")
    def validate_access(self) -> Self:
        days = 1 if self.role == "user" else 30
        if self.expires_at > time.time() + 86400 * days:
            raise ValueError(f"credential validity exceeds {days} day(s)")
        if bool(self.resources) != (self.role == "worker"):
            raise ValueError("only worker credentials must declare their resource slots")
        if len(set(self.resources)) != len(self.resources):
            raise ValueError("duplicate resource slots")
        return self


class Link(_Model):
    """One explicitly approved edge between a producer and a consumer binding."""

    producer: Kind
    artifact: Name = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*\.npz$")
    consumer: Kind
    asset_id: Name


MAX_HANDOFF_BYTES = 128 * 1024**2


class Manifest(_Model):
    """Plain data only. Installing a worker package never grants project permission."""

    title: str = Field(min_length=1, max_length=128)
    version: Name
    resource: Literal["cpu", "gpu"]
    input_format: Name
    outputs: dict[Name, Name]
    options: dict[str, Any]

    def digest(self) -> str:
        wire = json.dumps(self.model_dump(), sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(wire.encode()).hexdigest()

    @field_validator("options")
    @classmethod
    def local_schema(cls, schema: dict[str, Any]) -> dict[str, Any]:
        from jsonschema import Draft202012Validator
        from jsonschema.exceptions import SchemaError

        if schema.get("type") != "object" or len(json.dumps(schema)) > 32768:
            raise ValueError("expected a bounded JSON object schema")

        def visit(node: Any) -> None:
            if isinstance(node, list):
                for item in node:
                    visit(item)
            elif isinstance(node, dict):
                if any(
                    k in node for k in ("$ref", "$dynamicRef", "$recursiveRef", "$id", "$schema")
                ):
                    raise ValueError("use inline schemas without references")
                for value in node.values():
                    visit(value)

        visit(schema)
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            raise ValueError("invalid options schema") from exc
        return schema


class ProjectPolicy(_Model):
    plugins: dict[Kind, Manifest] = Field(default_factory=dict)
    links: list[Link] = Field(default_factory=list, max_length=256)

    kinds: list[Kind] | None = None
    asset_ids: list[Name] | None = None
    tasks: dict[Kind, list[Name]] | None = None
    backends: list[Kind] = Field(default_factory=list, max_length=64)
    max_queued: int = Field(default=1024, ge=1)
    max_running: int | None = Field(default=None, ge=1)

    def linked_assets(self, kind: str) -> set[str]:
        return {link.asset_id for link in self.links if link.consumer == kind}

    def plugin_digest(self, kind: str) -> str | None:
        return self.plugins[kind].digest() if kind in self.plugins else None

    def permits_solver(self, options: dict[str, Any]) -> bool:
        if "backend" in options:
            return options["backend"] in self.backends
        return not self.backends

    def allowed_assets(self, kind: str, requested: list[str]) -> set[str]:
        if self.kinds is not None and kind not in self.kinds:
            return set()
        assets = set(requested)
        if self.asset_ids is not None:
            assets.intersection_update(self.asset_ids)
        if self.tasks is not None:
            assets.intersection_update(self.tasks.get(kind, ()))
        return assets


class Settings(_Model):
    database: Path = Field(strict=False)
    lease_seconds: int = Field(default=60, ge=1, le=3600)
    credentials: list[Credential] = Field(min_length=1)
    projects: Mapping[Name, ProjectPolicy] | None = None

    @model_validator(mode="after")
    def validate_credentials(self) -> Self:
        if len({item.token_sha256 for item in self.credentials}) != len(self.credentials):
            raise ValueError("a bearer token can only identify one principal")
        if self.projects is not None and any(
            item.project not in self.projects for item in self.credentials
        ):
            raise ValueError("each credential must belong to a configured project")
        if str(self.database) == ":memory:":
            raise ValueError("use a persistent local database")
        return self

    def policy(self, project: str) -> ProjectPolicy:
        return ProjectPolicy() if self.projects is None else self.projects[project]


def _check_option(value: Any, depth: int) -> None:
    if depth > 6:
        raise ValueError("option nesting exceeds six levels")
    if isinstance(value, dict):
        for key, item in value.items():
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", key) or key.lower() in {
                "argv",
                "cmd",
                "command",
                "shell",
                "path",
                "executable",
                "env",
                "cwd",
            }:
                raise ValueError("invalid option name")
            _check_option(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _check_option(item, depth + 1)
    elif isinstance(value, str):
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,255}", value):
            raise ValueError("string options must be identifiers")
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("option must be finite")
    elif value is not None and not isinstance(value, int):
        raise ValueError("invalid option type")


class Artifact(_Model):
    id: Name
    sha256: Digest
    size_bytes: int = Field(ge=0, lt=2**63)


class Source(_Model):
    job_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    artifact: Artifact


class Submission(_Model):
    source: Source | None = None

    kind: Kind
    asset_id: Name
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("options")
    @classmethod
    def validate_options(cls, value: dict[str, Any]) -> dict[str, Any]:
        _check_option(value, 0)
        if len(json.dumps(value, separators=(",", ":"))) > 8192:
            raise ValueError("options exceed 8 KiB")
        return value


class Job(Submission):
    plugin_digest: Digest | None = None
    id: Name
    status: Status
    worker_id: Name | None
    resource: Resource | None
    progress: Progress
    stage: Name | None
    metrics: Metrics = Field(default_factory=dict)
    artifacts: list[Artifact]
    error_code: Name | None
    created_at: float
    updated_at: float
    lease_expires_at: float | None
    cancel_requested: bool


class JobList(_Model):
    jobs: list[Job]


class Claim(_Model):
    manifests: dict[Kind, Digest] = Field(default_factory=dict, max_length=64)
    accepts_sources: list[Name] = Field(default_factory=list, max_length=512)
    worker_id: Name
    resource: Resource
    kinds: list[Kind] = Field(min_length=1, max_length=64)
    backends: list[Kind] | None = Field(default=None, max_length=64)
    claim_token: LeaseToken | None = Field(default=None, repr=False)
    asset_ids: list[Name] = Field(min_length=1, max_length=512)


class ClaimResult(_Model):
    job: Job | None
    lease_token: LeaseToken | None = Field(repr=False)
    lease_seconds: int


class Heartbeat(_Model):
    lease_token: LeaseToken = Field(repr=False)
    progress: Progress | None = None
    stage: Name | None = None
    metrics: Metrics | None = None


class Finish(_Model):
    lease_token: LeaseToken = Field(repr=False)
    status: Literal["succeeded", "failed", "cancelled"]
    artifacts: list[Artifact] = Field(default_factory=list, max_length=64)
    error_code: Name | None = None

    @model_validator(mode="after")
    def validate_receipt(self) -> Self:
        if self.status == "succeeded" and self.error_code:
            raise ValueError("a successful job cannot have an error code")
        if len({a.id for a in self.artifacts}) != len(self.artifacts):
            raise ValueError("duplicate artifact id")
        return self


class Resolution(_Model):
    confirmed_stopped: bool = Field(strict=True)

    @field_validator("confirmed_stopped")
    @classmethod
    def require_confirmation(cls, value: bool) -> bool:
        if not value:
            raise ValueError("confirm that the original execution has stopped")
        return value
