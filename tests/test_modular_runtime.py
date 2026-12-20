"""Exercise approved handoffs using a real SQLite queue and isolated CPU worker."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import secrets
import sys
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from hhtools.remote.agent import create_server
from hhtools.remote.api import PREFIX
from hhtools.remote.auth import token_digest
from hhtools.remote.models import Manifest
from hhtools.remote.tasks import TaskContext
from hhtools.remote.worker import Worker, WorkerConfig
from hhtools.remote.workspace import Workspace, build_app


def load(name):
    file = Path(__file__).parents[1] / "examples" / "plugins" / name / f"hhtools_{name}.py"
    spec = importlib.util.spec_from_file_location("isolated_" + name, file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def setup(tmp_path):
    key, worker, other = [secrets.token_urlsafe(32) for _ in range(3)]
    link = dict(
        producer="retarget", consumer="clip_stats", asset_id="verified", artifact="motion.npz"
    )
    config = Workspace.model_validate(
        dict(
            database=tmp_path / "queue",
            artifact_root=tmp_path,
            projects={
                "lab": {
                    "tasks": {"retarget": ["a"], "clip_stats": ["verified"]},
                    "plugins": {"clip_stats": load("clip_stats").factory.manifest},
                    "links": [link],
                    "backends": ["frax"],
                },
                "other": {"tasks": {"clip_stats": ["verified"]}},
            },
            credentials=[
                dict(
                    subject=subject,
                    project=project,
                    role=role,
                    resources=resources,
                    expires_at=int(time.time()) + 600,
                    token_sha256=token_digest(token),
                )
                for subject, project, role, resources, token in [
                    ("u", "lab", "user", [], key),
                    ("node", "lab", "worker", ["cpu:0"], worker),
                    ("v", "other", "user", [], other),
                ]
            ],
        )
    )
    clients = [
        TestClient(
            build_app(config),
            base_url=f"http://testserver{PREFIX}/",
            headers={"Authorization": "Bearer " + token},
        )
        for token in (key, worker, other)
    ]
    return config, *clients


def test_mcp_discovery_preflight_and_submit(tmp_path):
    _, user, _, other = setup(tmp_path)
    mcp = create_server(user)
    assert user.get("catalog").json()["tasks"] == [{"kind": "retarget", "assets": ["a"]}]
    assert other.get("catalog").json()["tasks"] == [{"kind": "clip_stats", "assets": ["verified"]}]
    assert other.get("capabilities").json()["links"] == []

    async def call():
        assert {i.name for i in await mcp.list_tools()} == {
            "discover",
            "preflight",
            "submit",
            "jobs",
            "status",
            "cancel_job",
        }
        info = (await mcp.call_tool("discover", {})).structured_content
        assert info["links"][0]["consumer"] == "clip_stats"
        assert info["tools"][0]["backends"] == ["frax"]
        body = {"request": {"kind": "retarget", "asset_id": "a"}}
        dry = await mcp.call_tool("preflight", body)
        assert dry.structured_content["options"]["backend"] == "frax"
        assert user.get("jobs").json() == {"jobs": []}
        req = body | {"request_key": "test"}
        one = (await mcp.call_tool("submit", req)).structured_content
        assert one == (await mcp.call_tool("submit", req)).structured_content
        assert (await mcp.call_tool("cancel_job", {"job_id": one["id"]})).structured_content[
            "status"
        ] == "cancelled"

    asyncio.run(call())


@pytest.mark.parametrize("tamper", [False, True])
def test_handoff(tmp_path, monkeypatch, tamper):
    _, user, node, other = setup(tmp_path)
    created = user.post(
        "jobs", json={"kind": "retarget", "asset_id": "a"}, headers={"Idempotency-Key": "one"}
    ).json()
    claim = dict(worker_id="node", resource="cpu:0", asset_ids=["a"], kinds=["retarget"])
    lease = node.post("worker/claim", json=claim).json()
    folder = tmp_path / "lab" / created["id"]
    folder.mkdir(parents=True)
    path = folder / "motion.npz"
    q = np.zeros((4, 8))
    q[:, 6] = 1
    np.savez(path, joint_q=q, root_quat_format="xyzw", sample_rate=30)
    receipt = {
        "id": path.name,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "size_bytes": path.stat().st_size,
    }
    spec = dict(
        kind="clip_stats", asset_id="verified", source=dict(job_id=created["id"], artifact=receipt)
    )
    assert user.post("preflight", json=spec).status_code == 403
    result = node.post(
        f"worker/{created['id']}/finish",
        json={"lease_token": lease["lease_token"], "status": "succeeded", "artifacts": [receipt]},
    )
    assert result.status_code == 200
    assert other.post("preflight", json=spec).status_code == 404
    assert user.post("preflight", json=spec | {"options": {"fake": True}}).status_code == 422
    wrong = spec | {"source": spec["source"] | {"artifact": receipt | {"sha256": "a" * 64}}}
    assert user.post("preflight", json=wrong).status_code == 403
    queued = user.post("jobs", json=spec, headers={"Idempotency-Key": "two"}).json()
    assert (
        node.post(
            "worker/claim", json=claim | {"kinds": ["clip_stats"], "asset_ids": ["verified"]}
        ).json()["job"]
        is None
    )
    assert user.post("preflight", json=spec | {"source": None}).status_code == 422
    mismatch = claim | dict(
        kinds=["clip_stats"],
        asset_ids=["verified"],
        accepts_sources=["verified"],
        manifests={"clip_stats": "0" * 64},
    )
    assert queued["plugin_digest"] != "0" * 64
    assert node.post("worker/claim", json=mismatch).json()["job"] is None
    if tamper:
        path.write_bytes(b"changed")
    worker = WorkerConfig.model_validate(
        dict(
            server="http://127.0.0.1",
            token_file=tmp_path / "key",
            project="lab",
            worker_id="node",
            resource="cpu:0",
            artifact_root=tmp_path,
            state_dir=tmp_path / "state",
            min_free_bytes=0,
            tasks={
                "clip_stats": {
                    "handoff": {"verified": "file"},
                }
            },
        )
    )
    monkeypatch.setattr("hhtools.remote.worker.resolve_task", lambda _: load("clip_stats").factory)
    assert Worker(worker, node).once()
    done = user.get("jobs/" + queued["id"]).json()
    assert done["status"] == ("failed" if tamper else "succeeded"), done
    assert [a["id"] for a in done["artifacts"]] == ([] if tamper else ["stats.json"])


def test_links_and_schemas(tmp_path):
    config, *_ = setup(tmp_path)
    raw = config.model_dump()
    raw["projects"]["lab"]["links"][0]["artifact"] = "different.npz"
    with pytest.raises(ValueError):
        build_app(Workspace.model_validate(raw))
    with pytest.raises(ValidationError):
        Manifest.model_validate(
            load("clip_stats").factory.manifest
            | {
                "options": {
                    "type": "object",
                    "properties": {"x": {"$ref": "https://example.invalid"}},
                }
            }
        )


def test_umr_conversion(tmp_path):
    module = load("umr")
    xml = tmp_path / "robot.xml"
    xml.write_text(
        '<mujoco><worldbody><body><freejoint/><geom type="sphere" size=".1"/>'
        '<body><joint name="knee"/><geom type="sphere" size=".05"/></body></body>'
        "</worldbody></mujoco>"
    )
    q = np.zeros((6, 8))
    q[:, 3] = 1

    def write():
        np.savez(
            tmp_path / "umr.npz",
            qpos=q,
            fps=[30],
            robot_xml=str(xml),
            frame_ids=np.arange(6),
            robot_joint_names=np.asarray(["unused"], dtype=object),
        )

    write()
    module._export(tmp_path, xml)
    with np.load(tmp_path / "motion.npz", allow_pickle=False) as data:
        assert np.all(data["joint_q"][:, 6] == 1)
        assert data["dof_names"].tolist() == ["knee"]
    q[0, 0] = np.nan
    write()
    with pytest.raises(ValueError):
        module._export(tmp_path, xml)


def test_supermimic_budget_and_final_update(tmp_path):
    plugin = load("supermimic")
    context = TaskContext(
        tmp_path, tmp_path, {"iterations": 50}, {"python": sys.executable}, "gpu:0"
    )
    task = plugin.train(context)
    assert task.argv[task.argv.index("--device") + 1] == "cuda:0"
    for bad in (
        replace(context, resource="cpu:0"),
        replace(context, options={"iterations": 20}),
        replace(context, options={"resume": "unsafe"}),
    ):
        with pytest.raises(ValueError):
            plugin.train(bad)
    (tmp_path / "config.json").write_text('{"schedule":{"total_iterations":50}}')
    log = tmp_path / "worker.log"
    log.write_text("it 50 | 0.02 h | 0.2 it/s | updates 0 |")
    with pytest.raises(ValueError):
        task.finalize(tmp_path)
    log.write_text("it 50 | 0.02 h | 0.2 it/s | updates 4 |")
    task.finalize(tmp_path)


def test_worker_limits_and_strict_schema():
    from hhtools.remote.capabilities import check_options, describe
    from hhtools.remote.models import ProjectPolicy, Submission
    from hhtools.remote.tasks import task_manifest

    train = load("supermimic").train
    manifest = task_manifest(train, {"max_iterations": 200})
    assert manifest.digest() != task_manifest(train, {}).digest()
    assert manifest.options["properties"]["iterations"]["default"] == 200
    policy = ProjectPolicy(
        tasks={"legacy": ["clip"], "supermimic": ["clip"]}, plugins={"supermimic": manifest}
    )
    assert [tool["kind"] for tool in describe(policy)["tools"]] == ["supermimic"]
    valid = Submission(kind="supermimic", asset_id="clip", options={"iterations": 200})
    check_options(policy, valid)
    for value in (200.0, True, 201, 49):
        with pytest.raises(ValueError):
            check_options(policy, valid.model_copy(update={"options": {"iterations": value}}))


def test_changed_contract_invalidates_only_pending_plugin_jobs(tmp_path):
    config, user, *_ = setup(tmp_path)
    policy = config.projects["lab"]
    policy.links.clear()
    spec = {"kind": "clip_stats", "asset_id": "verified"}
    job = user.post("jobs", json=spec, headers={"Idempotency-Key": "changed"}).json()
    other = user.post(
        "jobs", json={"kind": "retarget", "asset_id": "a"}, headers={"Idempotency-Key": "keep"}
    ).json()
    policy.plugins["clip_stats"] = policy.plugins["clip_stats"].model_copy(update={"version": "2"})
    build_app(config)
    updated = user.get("jobs/" + job["id"]).json()
    assert (updated["status"], updated["error_code"]) == ("failed", "CONTRACT_CHANGED")
    assert user.get("jobs/" + other["id"]).json()["status"] == "queued"
