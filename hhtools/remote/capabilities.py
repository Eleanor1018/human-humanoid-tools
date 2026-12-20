"""Shared discovery and preflight for humans, MCP clients and the durable queue."""

from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator, validators
from pydantic import BaseModel, ConfigDict, ValidationError

from .models import MAX_HANDOFF_BYTES, Manifest, ProjectPolicy, Submission
from .options import Evaluate, Retarget, Train

_StrictValidator = validators.extend(
    Draft202012Validator,
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine(
        "integer", lambda _, value: type(value) is int
    ),
)


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _builtin(
    title: str,
    resource: str,
    source: str,
    outputs: dict[str, str],
    options: type[BaseModel] = Empty,
) -> Manifest:
    return Manifest.model_validate(
        dict(
            title=title,
            version="1",
            resource=resource,
            input_format=source,
            outputs=outputs,
            options=options.model_json_schema(),
        )
    )


BUILTINS = {
    "inspect": _builtin("Inspect", "cpu", "human", {"summary.json": "summary"}),
    "retarget": _builtin("Retarget", "cpu", "human", {"motion.npz": "robot.v1"}, Retarget),
    "prepare": _builtin(
        "PartyMimic prepare",
        "cpu",
        "robot.v1",
        {"input.npz": "party.rp1", "manifest.json": "manifest"},
    ),
    "train": _builtin(
        "PartyMimic train",
        "gpu",
        "party.rp1",
        {"last.pt": "party.weights", "train_log.csv": "metrics", "args.json": "config"},
        Train,
    ),
    "evaluate": _builtin(
        "PartyMimic evaluate", "gpu", "party.rp1", {"evaluation.json": "metrics"}, Evaluate
    ),
}


def manifests(policy: ProjectPolicy) -> dict[str, Manifest]:
    return BUILTINS | policy.plugins


def validate_links(policy: ProjectPolicy) -> None:
    if BUILTINS.keys() & policy.plugins.keys():
        raise ValueError("plugin cannot shadow a built-in task")
    tasks = manifests(policy)
    for link in policy.links:
        upstream, downstream = tasks.get(link.producer), tasks.get(link.consumer)
        if (
            not upstream
            or not downstream
            or upstream.outputs.get(link.artifact) != downstream.input_format
            or not policy.allowed_assets(link.consumer, [link.asset_id])
            or link.producer not in (policy.tasks or {})
        ):
            raise ValueError("invalid pipeline edge or incompatible artifact format")


def describe(policy: ProjectPolicy) -> dict[str, Any]:
    tasks = manifests(policy)
    allowed = {k: sorted(policy.allowed_assets(k, v)) for k, v in (policy.tasks or {}).items()}
    return {
        "version": 1,
        "max_handoff_bytes": MAX_HANDOFF_BYTES,
        "tools": [
            {
                "kind": kind,
                "assets": assets,
                **tasks[kind].model_dump(),
                "plugin_digest": policy.plugin_digest(kind),
                **({"backends": policy.backends} if kind == "retarget" else {}),
            }
            for kind, assets in allowed.items()
            if assets and kind in tasks
        ],
        "links": [
            edge.model_dump()
            for edge in policy.links
            if allowed.get(edge.producer) and edge.asset_id in allowed.get(edge.consumer, [])
        ],
    }


def valid_plugin_options(manifest: Manifest, options: dict[str, Any]) -> bool:
    return _StrictValidator(manifest.options).is_valid(options)


def check_options(policy: ProjectPolicy, spec: Submission) -> None:
    if spec.kind in policy.plugins:
        if not valid_plugin_options(policy.plugins[spec.kind], spec.options):
            raise ValueError("options do not match plugin schema")
    elif spec.kind in BUILTINS:
        model = {"retarget": Retarget, "train": Train, "evaluate": Evaluate}.get(spec.kind, Empty)
        try:
            model.model_validate(spec.options)
        except ValidationError:
            raise ValueError("options do not match task schema") from None
        if (
            spec.kind == "retarget"
            and spec.options.get("backend") not in (None, "frax", "newton")
            and spec.options.get("limit_frames") is not None
        ):
            raise ValueError("external clip solvers require a full motion")
        if spec.kind == "train" and spec.options.get("resume") and spec.options.get("init"):
            raise ValueError("choose resume or init")
