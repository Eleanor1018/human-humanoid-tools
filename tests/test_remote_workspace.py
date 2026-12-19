"""Exercise the assembled remote workspace with private, temporary CPU-only jobs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from typer.testing import CliRunner

from hhtools.cli import remote
from hhtools.io import save_motion
from hhtools.remote.api import PREFIX
from hhtools.remote.auth import token_digest
from hhtools.remote.worker import Worker, WorkerConfig, run
from hhtools.remote.workspace import Workspace, build_app


def _auth(token: str):
    return {"Authorization": "Bearer " + token}


def _token(root: Path, role: str) -> str:
    return (root / f"{role}.token").read_text().strip()


def _load(root: Path):
    server = Workspace.model_validate_json((root / "server.json").read_bytes())
    worker = WorkerConfig.model_validate_json((root / "worker.json").read_bytes())
    return server, worker


@pytest.fixture
def workspace(tmp_path, synthetic_terrain_motion):
    asset = tmp_path / "sample.npz"
    save_motion(synthetic_terrain_motion, asset)
    root = tmp_path / "workspace"
    result = CliRunner().invoke(
        remote.app, ["init", str(root), "--asset", str(asset), "--port", "8159"]
    )
    assert result.exit_code == 0, result.exception
    for role in ("user", "worker"):
        assert _token(root, role) not in result.output
    return root


def _two_projects(root):
    server, _ = _load(root)
    cfg = server.model_dump(mode="json")
    cfg["projects"]["other"] = {"tasks": {"train": ["other-motion"]}}
    other = secrets.token_urlsafe(32)
    cfg["credentials"].append(
        {
            "project": "other",
            "subject": "researcher",
            "role": "user",
            "expires_at": int(time.time()) + 90,
            "token_sha256": token_digest(other),
        }
    )
    return cfg, _auth(other)


def test_init_provisions_private_scoped_credentials_and_refuses_overwrite(workspace):
    root = workspace
    server, worker = _load(root)
    assert worker.server == "http://127.0.0.1:8159"
    assert worker.artifact_root == server.artifact_root == root / "artifacts"
    assert worker.token_file == root / "worker.token"
    assert worker.project == "research" and worker.resource == "cpu:0"
    assert server.projects["research"].tasks == {"inspect": ["clip"]}
    assert server.rtc is None and worker.allocation is None
    private = [root / name for name in ("user.token", "worker.token", "server.json", "worker.json")]
    original = [f.read_bytes() for f in private]
    if os.name == "posix":
        assert all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in private)
        assert all(stat.S_IMODE(d.stat().st_mode) == 0o700 for d in (root, root / "artifacts"))
    assert _token(root, "user") != _token(root, "worker")
    for item in server.credentials:
        secret = _token(root, item.role)
        assert token_digest(secret) == item.token_sha256
        assert all(secret.encode() not in text for text in original[2:])
        assert item.expires_at > time.time()
    asset = worker.tasks["inspect"].assets["clip"]
    again = CliRunner().invoke(remote.app, ["init", str(root), "--asset", str(asset)])
    assert again.exit_code != 0
    assert [f.read_bytes() for f in private] == original


@pytest.mark.skipif(os.name != "posix", reason="POSIX credential access bits")
def test_worker_refuses_unprotected_token_before_connect(workspace, monkeypatch):
    _, config = _load(workspace)
    config.token_file.chmod(0o644)
    monkeypatch.setattr(httpx, "Client", lambda **kw: pytest.fail("unexpected HTTP connection"))
    with pytest.raises(ValueError, match="private"):
        run(config, once=True)


def test_cli_serve_composes_private_fastapi_entrypoint(workspace, monkeypatch):
    import uvicorn

    launched = []

    def inspect_app(app, *, host, port, proxy_headers, **_kwargs):
        launched.append((host, port, proxy_headers))
        with TestClient(app) as http:
            page = http.get("/")
            assert page.status_code == 200 and "app-root" in page.text
            assert "no-store" in page.headers["cache-control"]
            assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
            assert page.headers["referrer-policy"] == "no-referrer"
            scripts = re.findall(r'src="\./(assets/[^"]+\.js)"', page.text)
            assert scripts and all(http.get("/" + script).status_code == 200 for script in scripts)
            assert http.get("/hhtools-robot.svg").status_code == 200
            assert http.get(PREFIX + "/catalog").status_code == 401
            for path in ("/api/jobs", "/api/agent/v1/jobs", "/docs", "/openapi.json"):
                assert http.get(path).status_code == 404

    monkeypatch.setattr(uvicorn, "run", inspect_app)
    result = CliRunner().invoke(
        remote.app, ["serve", str(workspace / "server.json"), "--port", "8123"]
    )
    assert result.exit_code == 0, result.exception
    assert launched == [("127.0.0.1", 8123, False)]


def test_mount_and_binding_validation(workspace):
    server, worker = _load(workspace)
    with pytest.raises(ValueError, match="mount"):
        build_app(server.model_copy(update={"artifact_root": workspace / "missing"}))
    cfg = worker.model_dump(mode="json")
    for changes in (
        {"server": "http://example.invalid"},
        {"server": "https://user@example.invalid"},
        {"tasks": {"inspect": {"assets": {"clip": "relative.npz"}}}},
        {"tasks": {"train": cfg["tasks"]["inspect"]}},
        {"resource": "gpu:0"},
        {
            "resource": "gpu:0",
            "allocation": {"gpu_uuid": "GPU-" + "1" * 36},
            "tasks": {"prepare": cfg["tasks"]["inspect"]},
        },
    ):
        with pytest.raises(ValidationError):
            WorkerConfig.model_validate(cfg | changes)


def test_catalog_intersection_and_no_remote_paths_or_cross_project_visibility(workspace):
    cfg, other = _two_projects(workspace)
    cfg["projects"]["research"].update(
        kinds=["inspect"],
        asset_ids=["clip"],
        tasks={"inspect": ["clip", "private"], "prepare": ["clip"]},
    )
    me = _auth(_token(workspace, "user"))
    with TestClient(build_app(Workspace.model_validate(cfg))) as http:
        response = http.get(PREFIX + "/catalog", headers=me)
        assert response.json()["tasks"] == [{"kind": "inspect", "assets": ["clip"]}]
        assert not response.json()["rtc"] and not response.json()["replay"]
        assert str(workspace) not in response.text and "token_sha256" not in response.text
        assert http.get(PREFIX + "/catalog", headers=other).json()["tasks"] == [
            {"kind": "train", "assets": ["other-motion"]}
        ]
        assert http.get(PREFIX + "/rtc/config", headers=me).status_code == 404
        worker = _auth(_token(workspace, "worker"))
        assert http.get(PREFIX + "/catalog", headers=worker).status_code == 403
        for kind, asset_id in (
            ("inspect", "private"),
            ("prepare", "clip"),
            ("train", "other-motion"),
        ):
            denied = http.post(
                PREFIX + "/jobs",
                json={"kind": kind, "asset_id": asset_id},
                headers=me | {"Idempotency-Key": "denied"},
            )
            assert denied.status_code == 403
        accepted = http.post(
            PREFIX + "/jobs",
            json={"kind": "inspect", "asset_id": "clip"},
            headers=me | {"Idempotency-Key": "allowed"},
        )
        assert accepted.status_code == 202 and str(workspace) not in accepted.text
        assert http.get(PREFIX + "/jobs", headers=other).json()["jobs"] == []


def _completed(http, workspace, *, status="succeeded"):
    user = _auth(_token(workspace, "user"))
    worker = _auth(_token(workspace, "worker"))
    job = http.post(
        PREFIX + "/jobs",
        json={"kind": "inspect", "asset_id": "clip"},
        headers=user | {"Idempotency-Key": "download"},
    ).json()
    job_id = job["id"]
    offer = http.post(
        PREFIX + "/worker/claim",
        headers=worker,
        json={
            "worker_id": "node1",
            "resource": "cpu:0",
            "kinds": ["inspect"],
            "asset_ids": ["clip"],
        },
    ).json()
    assert offer["job"]["id"] == job_id
    directory = workspace / "artifacts" / "research" / job_id
    directory.mkdir(parents=True)
    receipts = []
    for name, data in (("summary.json", b'{"frames":1}'), ("last.pt", b"private")):
        (directory / name).write_bytes(data)
        receipts.append(
            {"id": name, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        )
    done = http.post(
        f"{PREFIX}/worker/{job_id}/finish",
        headers=worker,
        json={"lease_token": offer["lease_token"], "status": status, "artifacts": receipts},
    )
    assert done.status_code == 200
    return f"{PREFIX}/jobs/{job_id}/artifacts/", directory


def test_download_requires_project_receipt_allowlist_and_unchanged_bytes(workspace):
    cfg, other = _two_projects(workspace)
    me = _auth(_token(workspace, "user"))
    with TestClient(build_app(Workspace.model_validate(cfg))) as http:
        route, folder = _completed(http, workspace)
        uri = route + "summary.json"
        source = folder / "summary.json"
        original = source.read_bytes()
        response = http.get(uri, headers=me)
        assert response.content == original
        assert response.headers["content-disposition"] == 'attachment; filename="summary.json"'
        assert response.headers["cache-control"] == "no-store"
        assert http.get(uri).status_code == 401
        assert http.get(uri, headers=other).status_code == 404
        assert http.get(uri, headers=_auth(_token(workspace, "worker"))).status_code == 403
        assert http.get(route + "last.pt", headers=me).status_code == 404
        (folder / "evaluation.json").write_bytes(original)
        assert http.get(route + "evaluation.json", headers=me).status_code == 404
        for modified in (b"x" * len(original), original + b"x"):
            source.write_bytes(modified)
            denied = http.get(uri, headers=me)
            assert denied.status_code == 409 and str(folder) not in denied.text
        source.write_bytes(original)
    cfg["max_download_bytes"] = len(original) - 1
    with TestClient(build_app(Workspace.model_validate(cfg))) as http:
        assert http.get(uri, headers=me).status_code == 413


@pytest.mark.parametrize("replace", ["file", "directory", "project"])
def test_download_rejects_symlinks_even_when_digest_matches(workspace, replace):
    server, _ = _load(workspace)
    with TestClient(build_app(server)) as http:
        route, folder = _completed(http, workspace)
        target = {"file": folder / "summary.json", "directory": folder, "project": folder.parent}[
            replace
        ]
        external = workspace / "elsewhere"
        target.rename(external)
        target.symlink_to(external, target_is_directory=external.is_dir())
        response = http.get(route + "summary.json", headers=_auth(_token(workspace, "user")))
        assert response.status_code == 409
        assert str(external) not in response.text


def test_failed_job_artifact_is_unavailable(workspace):
    server, _ = _load(workspace)
    with TestClient(build_app(server)) as http:
        route, _ = _completed(http, workspace, status="failed")
        assert (
            http.get(route + "summary.json", headers=_auth(_token(workspace, "user"))).status_code
            == 404
        )


def test_optional_rtc_honors_project_and_role_without_media_session(workspace):
    pytest.importorskip("aiortc")
    pytest.importorskip("mujoco")
    cfg, other = _two_projects(workspace)
    cfg["rtc"] = {
        "scenes": {"demo": {"projects": ["research"]}, "private": {"projects": ["other"]}}
    }
    me = _auth(_token(workspace, "user"))
    endpoint = PREFIX + "/rtc/config"
    with TestClient(build_app(Workspace.model_validate(cfg))) as http:
        assert http.get(PREFIX + "/catalog", headers=me).json()["rtc"]
        assert http.get(endpoint).status_code == 401
        assert http.get(endpoint, headers=_auth(_token(workspace, "worker"))).status_code == 403
        assert http.get(endpoint, headers=me).json()["scenes"] == ["demo"]
        assert http.get(endpoint, headers=other).json()["scenes"] == ["private"]
        denied = http.post(
            PREFIX + "/rtc/offer",
            headers=me,
            json={"scene": "private", "type": "offer", "sdp": "v=0"},
        )
        assert denied.status_code == 404
    for name, project in (("job-reserved", "research"), ("missing", "unknown")):
        cfg["rtc"] = {"scenes": {name: {"projects": [project]}}}
        with pytest.raises(ValueError):
            build_app(Workspace.model_validate(cfg))


@pytest.mark.parametrize(
    "change",
    [
        {"worker_id": "other"},
        {"project": "other"},
        {"resource": "cpu:1"},
    ],
)
def test_worker_rejects_mismatched_identity_before_assignment(workspace, change):
    server, cfg = _load(workspace)
    with TestClient(
        build_app(server),
        base_url=cfg.server + PREFIX + "/",
        headers=_auth(_token(workspace, "worker")),
    ) as http:
        worker = Worker(cfg.model_copy(update=change), http)
        with pytest.raises(ValueError, match="identity"):
            worker.identify()
    assert not cfg.state_dir.exists()


def test_worker_lost_finish_response_retries_durable_receipt_without_reexecuting(workspace):
    server, cfg = _load(workspace)
    cfg = cfg.model_copy(update={"min_free_bytes": 0})
    worker_auth = _auth(_token(workspace, "worker"))
    user = _auth(_token(workspace, "user"))
    endpoint = cfg.server + PREFIX + "/"
    requests = []

    def lose_first_finish(response):
        requests.append(response.request.url.path)
        if response.request.url.path.endswith("/finish"):
            assert response.status_code == 200
            raise httpx.ReadTimeout("lost response after commit", request=response.request)

    with TestClient(build_app(server), base_url=endpoint, headers=worker_auth) as http:
        job = http.post(
            "jobs",
            json={"kind": "inspect", "asset_id": "clip"},
            headers=user | {"Idempotency-Key": "first"},
        ).json()
        job_id = job["id"]
        worker = Worker(cfg, http)
        worker.identify()
        http.event_hooks["response"].append(lose_first_finish)
        with pytest.raises(httpx.ReadTimeout):
            worker.once()
        http.event_hooks["response"].clear()
        done = http.get("jobs/" + job_id, headers=user).json()
        assert done["status"] == "succeeded", done.get("error_code")
        assert requests.count(PREFIX + "/worker/claim") == 1
        (pending,) = tuple(cfg.state_dir.glob("*.pending"))
        if os.name == "posix":
            assert stat.S_IMODE(pending.stat().st_mode) == 0o600
        assert _token(workspace, "worker").encode() not in pending.read_bytes()
        original = pending.read_bytes()
        artifact = cfg.artifact_root / cfg.project / job_id / "summary.json"
        assert json.loads(artifact.read_bytes())["frames"] == 1
        mtime = artifact.stat().st_mtime_ns
        next_id = http.post(
            "jobs",
            json={"kind": "inspect", "asset_id": "clip"},
            headers=user | {"Idempotency-Key": "second"},
        ).json()["id"]

    with TestClient(build_app(server), base_url=endpoint, headers=worker_auth) as http:
        requests.clear()
        http.event_hooks["response"].append(
            lambda response: requests.append(response.request.url.path)
        )
        wrong = Worker(cfg.model_copy(update={"server": "https://different.invalid"}), http)
        with pytest.raises(ValueError, match="pending"):
            wrong.once()
        assert not requests and pending.read_bytes() == original
        restarted = Worker(cfg, http)
        restarted.identify()
        requests.clear()
        assert restarted.once()
        assert requests == [f"{PREFIX}/worker/{job_id}/finish"]
        assert not pending.exists() and artifact.stat().st_mtime_ns == mtime
        assert http.get("jobs/" + job_id, headers=user).json() == done
        assert http.get("jobs/" + next_id, headers=user).json()["status"] == "queued"


def test_init_with_robot_projects_only_configured_retarget_backend(workspace):
    _, first_config = _load(workspace)
    asset = first_config.tasks["inspect"].assets["clip"]
    root = workspace.parent / "robot"
    result = CliRunner().invoke(
        remote.app,
        [
            "init",
            str(root),
            "--asset",
            str(asset),
            "--robot",
            "rp1",
            "--skeleton",
            "smplx",
            "--rtc",
        ],
    )
    assert result.exit_code == 0, result.exception
    server, worker = _load(root)
    assert worker.tasks["retarget"].settings == {"robot": "rp1", "skeleton": "smplx"}
    assert server.rtc.scenes["demo"].projects == ["research"]
    # The optional RTC package is not needed to submit a retarget job.
    with TestClient(build_app(server.model_copy(update={"rtc": None}))) as http:
        user = _auth(_token(root, "user"))
        catalog = http.get(PREFIX + "/catalog", headers=user).json()
        assert catalog["backends"] == ["frax"]
        for backend, expected in (("unregistered", 403), ("frax", 202)):
            response = http.post(
                PREFIX + "/jobs",
                headers=user | {"Idempotency-Key": "choose-solver"},
                json={"kind": "retarget", "asset_id": "clip", "options": {"backend": backend}},
            )
            assert response.status_code == expected
        assert http.get(PREFIX + "/jobs", headers=user).json()["jobs"][0]["status"] == "queued"


def test_worker_entrypoint_uses_project_token_and_no_external_transport(workspace, monkeypatch):
    server, cfg = _load(workspace)
    app = build_app(server)
    calls = []

    def in_process_client(*, base_url, headers, trust_env, follow_redirects, **_kwargs):
        assert not trust_env and not follow_redirects
        assert headers == _auth(_token(workspace, "worker"))
        assert str(base_url).rstrip("/") == cfg.server + PREFIX
        client = TestClient(app, base_url=base_url, headers=headers)
        client.event_hooks["request"].append(lambda req: calls.append(req.url.path))
        return client

    monkeypatch.setattr(httpx, "Client", in_process_client)
    result = CliRunner().invoke(remote.app, ["worker", str(workspace / "worker.json"), "--once"])
    assert result.exit_code == 0, result.exception
    assert calls[0] == PREFIX + "/worker/me"
    assert _token(workspace, "worker") not in result.output


def test_policy_restart_pins_default_and_skips_previously_allowed_solver(workspace):
    server, _ = _load(workspace)
    cfg = server.model_dump(mode="json")
    project = cfg["projects"]["research"]
    project.update(tasks={"retarget": ["clip"]}, backends=["frax", "newton"])
    user = _auth(_token(workspace, "user"))
    worker = _auth(_token(workspace, "worker"))
    job = {"kind": "retarget", "asset_id": "clip"}
    with TestClient(build_app(Workspace.model_validate(cfg))) as http:
        first = http.post(PREFIX + "/jobs", json=job, headers=user | {"Idempotency-Key": "auto"})
        assert first.status_code == 202
        assert first.json()["options"]["backend"] == "frax"
        second = http.post(
            PREFIX + "/jobs",
            json=job | {"options": {"backend": "newton"}},
            headers=user | {"Idempotency-Key": "explicit"},
        )
        assert second.status_code == 202
    project["backends"] = ["newton"]
    with TestClient(build_app(Workspace.model_validate(cfg))) as http:
        denied = http.post(
            PREFIX + "/jobs",
            json=job | {"options": {"backend": "frax"}},
            headers=user | {"Idempotency-Key": "post-change"},
        )
        assert denied.status_code == 403
        response = http.post(
            PREFIX + "/worker/claim",
            headers=worker,
            json={
                "worker_id": "node1",
                "resource": "cpu:0",
                "kinds": ["retarget"],
                "asset_ids": ["clip"],
            },
        )
        assert response.status_code == 200
        assert response.json()["job"]["id"] == second.json()["id"]
        previous = http.get(PREFIX + "/jobs/" + first.json()["id"], headers=user).json()
        assert previous["status"] == "queued" and previous["options"]["backend"] == "frax"
