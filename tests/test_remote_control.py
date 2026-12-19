"""Remote API integration and competing-controller tests. No solver, GPU, or network."""

from __future__ import annotations

import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from pydantic import ValidationError

from hhtools.remote import store
from hhtools.remote.api import PREFIX, Settings, create_app, require_user
from hhtools.remote.auth import require_user_credential, token_digest
from hhtools.remote.models import Credential, Identity, ProjectPolicy

_SPEC = {"kind": "frax", "asset_id": "walk.01", "options": {"seed": 1, "smoke": True}}
_CLAIM = {
    "worker_id": "node",
    "resource": "gpu:1",
    "kinds": ["frax"],
    "asset_ids": ["walk.01"],
}
_ARTIFACT = {"id": "motion.npz", "sha256": "7" * 64, "size_bytes": 8000}
_TOKENS = {who: secrets.token_urlsafe(32) for who in ("a", "b", "wa", "wb", "other", "new")}


def _headers(who: str, key: str | None = None) -> dict[str, str]:
    headers = {"Authorization": "Bearer " + _TOKENS[who]}
    if key is not None:
        headers["Idempotency-Key"] = key
    return headers


def _credential(who, project, worker=None):
    return Credential(
        subject=worker or "operator",
        project=project,
        role="worker" if worker else "user",
        resources=["cpu:0", "gpu:1"] if worker else [],
        expires_at=int(time.time()) + (86400 * 10 if worker else 3600),
        token_sha256=token_digest(_TOKENS[who]),
    )


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        database=tmp_path / "remote" / "queue.sqlite",
        credentials=[
            _credential("a", "alpha"),
            _credential("b", "beta"),
            _credential("wa", "alpha", "node"),
            _credential("wb", "beta", "node"),
            _credential("other", "alpha", "other"),
        ],
        lease_seconds=30,
    )


def _client(settings):
    return TestClient(
        create_app(settings),
        base_url="https://remote.invalid" + PREFIX,
        client=("192.0.2.100", 443),
    )


@pytest.fixture
def client(settings):
    with _client(settings) as http:
        yield http


def _submit(http, key="k", who="a", **changes):
    resp = http.post("/jobs", json=_SPEC | changes, headers=_headers(who, key))
    assert resp.status_code == 202, resp.text
    return resp.json()


def _claim(http, who="wa", **changes):
    resp = http.post("/worker/claim", json=_CLAIM | changes, headers=_headers(who))
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    return resp.json()


def test_independent_roles_and_rtc_dependency(settings):
    app = create_app(settings)

    @app.get(PREFIX + "/signaling")
    def signaling(user: Identity = Depends(require_user)):
        return f"{user.project}:{user.subject}"

    @app.get(PREFIX + "/session-expiry")
    def expiry(credential: Credential = Depends(require_user_credential)):
        return credential.expires_at

    with TestClient(app, base_url="https://testserver" + PREFIX) as http:
        assert http.get("/session-expiry", headers=_headers("wa")).status_code == 403
        assert (
            http.get("/session-expiry", headers=_headers("a")).json()
            == settings.credentials[0].expires_at
        )
        assert http.get("/me").status_code == 401
        assert http.get("/me?token=" + _TOKENS["a"]).status_code == 401
        assert http.get("/me", headers={"Authorization": "Bearer bad"}).status_code == 401
        dup = list(_headers("a").items()) + list(_headers("b").items())
        assert http.get("/me", headers=dup).status_code == 401
        assert http.get("/me", headers=_headers("a")).json() == {
            "project": "alpha",
            "subject": "operator",
        }
        assert http.get("/worker/me", headers=_headers("wa")).json() == {
            "project": "alpha",
            "subject": "node",
            "resources": ["cpu:0", "gpu:1"],
        }
        assert http.get("/worker/me", headers=_headers("a")).status_code == 403
        assert http.get("/signaling", headers=_headers("a")).json() == "alpha:operator"
        assert http.get("/signaling", headers=_headers("wa")).status_code == 403
        assert http.get("/jobs", headers=_headers("wa")).status_code == 403
        assert http.post("/worker/claim", headers=_headers("a"), json=_CLAIM).status_code == 403
        assert http.post("/jobs", json=_SPEC, headers=_headers("wa", "k")).status_code == 403


def test_config_and_expiration(settings):
    base = settings.model_dump()
    user = base["credentials"][0]
    worker = base["credentials"][2]
    for invalid in (
        [user, user],
        [user | {"expires_at": int(time.time()) + 86410}],
        [worker | {"expires_at": int(time.time()) + 31 * 86400}],
        [worker | {"resources": []}],
        [worker | {"resources": ["gpu:01"]}],
        [user | {"resources": ["cpu:1"]}],
    ):
        with pytest.raises(ValidationError):
            Settings.model_validate(base | {"credentials": invalid})
    with pytest.raises(ValidationError):
        Settings.model_validate(base | {"projects": {"alpha": {}}})
    with pytest.raises(ValueError):
        token_digest("short")
    expired = Settings.model_validate(base | {"credentials": [user | {"expires_at": 10}]})
    with _client(expired) as http:
        assert http.get("/me", headers=_headers("a")).status_code == 401


def test_project_isolation_and_global_slot(client):
    alpha = _submit(client)
    beta = _submit(client, who="b")
    assert alpha["id"] != beta["id"]
    assert client.get("/jobs", headers=_headers("b")).json()["jobs"] == [beta]
    route = f"/jobs/{alpha['id']}"
    assert client.get(route, headers=_headers("b")).status_code == 404
    assert client.post(route + "/cancel", headers=_headers("b")).status_code == 404
    assert (
        client.post(
            route + "/resolve", json={"confirmed_stopped": True}, headers=_headers("b")
        ).status_code
        == 404
    )
    first = _claim(client)
    assert first["job"]["id"] == alpha["id"]
    assert _claim(client, "wb")["job"] is None
    assert _claim(client, "wb", resource="cpu:0")["job"]["id"] == beta["id"]
    assert first["lease_token"] not in client.get(route, headers=_headers("a")).text
    assert first["lease_token"] not in client.get("/jobs", headers=_headers("a")).text
    for action, body in (("heartbeat", {}), ("finish", {"status": "succeeded"})):
        endpoint = f"/worker/{alpha['id']}/{action}"
        payload = body | {"lease_token": first["lease_token"]}
        assert client.post(endpoint, json=payload, headers=_headers("wb")).status_code == 404
        assert client.post(endpoint, json=payload, headers=_headers("other")).status_code == 409
        payload["lease_token"] = secrets.token_urlsafe(32)
        assert client.post(endpoint, json=payload, headers=_headers("wa")).status_code == 409


@pytest.mark.parametrize(
    "change",
    [
        {"asset_id": "../motions/x"},
        {"asset_id": "D:\\x"},
        {"kind": "demo.module"},
        {"cmd": "run"},
        {"project": "beta"},
        {"options": {"command": "run"}},
        {"options": {"solver": "/files"}},
        {"options": {"arg": "run && command"}},
        {"options": {"a": [[[[[[1]]]]]]}},
        {"options": {"a": ["a" * 120] * 100}},
    ],
)
def test_validate_submission(client, change):
    resp = client.post("/jobs", json=_SPEC | change, headers=_headers("a", "k"))
    assert resp.status_code == 422
    assert client.get("/jobs", headers=_headers("a")).json()["jobs"] == []


def test_body_and_header_limits(client):
    resp = client.post("/jobs", json=_SPEC, headers=_headers("a"))
    assert resp.status_code == 422
    headers = list(_headers("a", "k").items()) + [("idempotency-key", "K")]
    assert client.post("/jobs", json=_SPEC, headers=headers).status_code == 400
    for body in (b"a" * 150000, iter([b"a" * 80000, b"b" * 80000])):
        resp = client.post(
            "/jobs", content=body, headers=_headers("a", "k") | {"Content-Type": "application/json"}
        )
        assert resp.status_code == 413
    malformed = client.post(
        "/worker/x/heartbeat", json={"lease_token": "never-reflect-this"}, headers=_headers("wa")
    )
    assert malformed.status_code == 422 and "never-reflect-this" not in malformed.text


def test_project_policy_and_parallel_resource_cap(settings):
    policy = ProjectPolicy(kinds=["frax"], asset_ids=["walk.01"], max_queued=2, max_running=1)
    cfg = settings.model_copy(update={"projects": {"alpha": policy, "beta": ProjectPolicy()}})
    with _client(cfg) as http:
        for change in ({"kind": "another"}, {"asset_id": "not_allowed"}):
            resp = http.post("/jobs", json=_SPEC | change, headers=_headers("a", "blocked"))
            assert resp.status_code == 403
        j1 = _submit(http)
        j2 = _submit(http, "next")
        assert _submit(http)["id"] == j1["id"]
        assert http.post("/jobs", json=_SPEC, headers=_headers("a", "k3")).status_code == 429
        assert _claim(http, asset_ids=["other"])["job"] is None
        assert _claim(http, kinds=["another"])["job"] is None
        for change in ({"worker_id": "other"}, {"resource": "gpu:2"}):
            resp = http.post("/worker/claim", json=_CLAIM | change, headers=_headers("wa"))
            assert resp.status_code == 403
        assert _claim(http)["job"]["id"] == j1["id"]
        assert _claim(http, resource="cpu:0")["job"] is None
        assert (
            http.post(f"/jobs/{j2['id']}/cancel", headers=_headers("a")).json()["status"]
            == "cancelled"
        )
        assert _submit(http, "k3")["status"] == "queued"


def test_restart_rotation_and_terminal_receipt(settings):
    with _client(settings) as http:
        job = _submit(http)
        claim = _claim(http)
    job_id = job["id"]
    lease = {"lease_token": claim["lease_token"]}
    rotated = settings.model_copy(
        update={"credentials": [settings.credentials[0], _credential("new", "alpha", "node")]}
    )
    with _client(rotated) as http:
        assert _submit(http, options={"smoke": True, "seed": 1})["id"] == job_id
        conflict = http.post("/jobs", json=_SPEC | {"options": {}}, headers=_headers("a", "k"))
        assert conflict.status_code == 409
        hb = f"/worker/{job_id}/heartbeat"
        assert http.post(hb, json=lease, headers=_headers("wa")).status_code == 401
        first = http.post(
            hb, json=lease | {"progress": 0.7, "stage": "solve"}, headers=_headers("new")
        ).json()
        assert first["lease_expires_at"] >= claim["job"]["lease_expires_at"]
        progress = http.post(hb, json=lease | {"progress": 0.2}, headers=_headers("new")).json()
        assert progress["progress"] == 0.7 and progress["stage"] == "solve"
        endpoint = f"/worker/{job_id}/finish"
        payload = lease | {"status": "succeeded", "artifacts": [_ARTIFACT]}
        for artifacts in ([_ARTIFACT, _ARTIFACT], [_ARTIFACT | {"id": "../file"}]):
            assert (
                http.post(
                    endpoint, json=payload | {"artifacts": artifacts}, headers=_headers("new")
                ).status_code
                == 422
            )
        finished = http.post(endpoint, json=payload, headers=_headers("new")).json()
        assert finished["status"] == "succeeded" and finished["progress"] == 1
        assert finished["artifacts"] == [_ARTIFACT] and finished["lease_expires_at"] is None
        assert http.post(endpoint, json=payload, headers=_headers("new")).json() == finished
        assert (
            http.post(
                endpoint, json=payload | {"status": "failed"}, headers=_headers("new")
            ).status_code
            == 409
        )
        assert http.post(hb, json=lease, headers=_headers("new")).status_code == 409
    with _client(rotated) as http:
        assert http.get(f"/jobs/{job_id}", headers=_headers("a")).json() == finished
    for path in settings.database.parent.glob("*"):
        for secret in (*_TOKENS.values(), claim["lease_token"]):
            assert secret.encode() not in path.read_bytes()


@pytest.mark.parametrize("cancel", [False, True])
def test_lost_preserves_original_execution(client, monkeypatch, cancel):
    job_id = _submit(client)["id"]
    other = _submit(client, "k2")
    claim = _claim(client)
    route = f"/jobs/{job_id}"
    confirm = {"confirmed_stopped": True}
    user = _headers("a")
    assert client.post(route + "/resolve", json=confirm, headers=user).status_code == 409
    clock = [claim["job"]["lease_expires_at"] + 1]
    monkeypatch.setattr(store, "time", SimpleNamespace(time=lambda: clock[0]))
    assert client.get(route, headers=user).json()["status"] == "lost"
    assert _claim(client)["job"] is None
    if cancel:
        assert client.post(route + "/cancel", headers=user).json()["cancel_requested"]
    lease = {"lease_token": claim["lease_token"]}
    endpoint = f"/worker/{job_id}"
    resumed = client.post(endpoint + "/heartbeat", json=lease, headers=_headers("wa")).json()
    assert resumed["status"] == ("cancelling" if cancel else "running")
    assert client.post(route + "/resolve", json=confirm, headers=user).status_code == 409
    clock[0] += 31
    for false in (False, 1, "true"):
        denied = client.post(route + "/resolve", json={"confirmed_stopped": false}, headers=user)
        assert denied.status_code == 422
    done = client.post(route + "/resolve", json=confirm, headers=user).json()
    assert done["status"] == ("cancelled" if cancel else "failed")
    assert done["error_code"] == "WORKER_LOST"
    assert client.post(route + "/resolve", json=confirm, headers=user).json() == done
    assert _claim(client)["job"]["id"] == other["id"]
    assert (
        client.post(endpoint + "/heartbeat", json=lease, headers=_headers("wa")).status_code == 409
    )
    assert (
        client.post(
            endpoint + "/finish", json=lease | {"status": "succeeded"}, headers=_headers("wa")
        ).status_code
        == 409
    )


def test_running_cancel_keeps_reservation_until_finish(client):
    job = _submit(client)
    other = _submit(client, "k2")
    claim = _claim(client)
    route = f"/jobs/{job['id']}/cancel"
    assert client.post(route, headers=_headers("a")).json()["status"] == "cancelling"
    assert _claim(client)["job"] is None
    finished = client.post(
        f"/worker/{job['id']}/finish",
        json={"lease_token": claim["lease_token"], "status": "cancelled"},
        headers=_headers("wa"),
    ).json()
    assert finished["status"] == "cancelled"
    assert _claim(client)["job"]["id"] == other["id"]


def test_concurrent_submission_and_claim_across_controllers(settings):
    with _client(settings) as a, _client(settings) as b, ThreadPoolExecutor(8) as pool:
        clients = [a, b] * 8
        jobs = list(pool.map(_submit, clients))
        assert len({job["id"] for job in jobs}) == 1
        offers = list(
            pool.map(
                lambda i: _claim(clients[i], resource=("gpu:1", "cpu:0")[i % 2]),
                range(len(clients)),
            )
        )
        winners = [offer for offer in offers if offer["job"]]
        assert len(winners) == 1
        slot = "cpu:0" if winners[0]["job"]["resource"] == "gpu:1" else "gpu:1"
        for i in range(4):
            _submit(a, key=f"next-{i}")
        offers = list(pool.map(lambda http: _claim(http, resource=slot), clients))
        assert sum(offer["job"] is not None for offer in offers) == 1
        states = [job["status"] for job in a.get("/jobs", headers=_headers("a")).json()["jobs"]]
        assert states.count("running") == 2 and states.count("queued") == 3


def test_metrics_are_bounded_snapshot_across_restarts(settings):
    with _client(settings) as http:
        route = f"/worker/{_submit(http)['id']}/heartbeat"
        auth = _headers("wa")
        lease = {"lease_token": _claim(http)["lease_token"]}
        for metrics in ({"x": "NaN"}, {"x": True}, {"x/y": 1}, {f"x{i}": i for i in range(13)}):
            assert (
                http.post(route, json=lease | {"metrics": metrics}, headers=auth).status_code == 422
            )
        # A large exponent decoded to infinity must not end up in a JSON response.
        body = '{"lease_token":"' + lease["lease_token"] + '","metrics":{"loss":1e999}}'
        assert (
            http.post(
                route, content=body, headers=auth | {"Content-Type": "application/json"}
            ).status_code
            == 422
        )
        for metrics in ({"loss": 0.5, "step": 42}, {"reward": -3.0}):
            updated = http.post(route, json=lease | {"metrics": metrics}, headers=auth)
            assert updated.json()["metrics"] == metrics
    with _client(settings) as http:
        assert http.post(route, json=lease, headers=auth).json()["metrics"] == {"reward": -3.0}
        assert http.post(route, json=lease | {"metrics": {}}, headers=auth).json()["metrics"] == {}


def test_project_pair_policy_applies_to_preexisting_queue(settings):
    with _client(settings) as http:
        old = _submit(http, "old", asset_id="one")
        allowed = _submit(http, "valid", asset_id="two")
    policy = ProjectPolicy(
        kinds=["frax", "inspect"],
        asset_ids=["one", "two"],
        tasks={"frax": ["two", "three"], "inspect": ["one"], "train": ["two"]},
    )
    cfg = settings.model_copy(update={"projects": {"alpha": policy, "beta": ProjectPolicy()}})
    with _client(cfg) as http:
        for kind, asset in (("frax", "one"), ("frax", "three"), ("train", "two")):
            denied = http.post(
                "/jobs", json={"kind": kind, "asset_id": asset}, headers=_headers("a", "denied")
            )
            assert denied.status_code == 403
        assert _claim(http, asset_ids=["one"])["job"] is None
        claim = _claim(http, kinds=["frax", "inspect"], asset_ids=["one", "two"])
        assert claim["job"]["id"] == allowed["id"]
        assert http.get("/jobs/" + old["id"], headers=_headers("a")).json()["status"] == "queued"


def test_dropped_claim_reply_is_recoverable_only_before_ack(client):
    job_id = _submit(client)["id"]
    nonce = secrets.token_urlsafe(32)
    first = _claim(client, claim_token=nonce)
    assert _claim(client, claim_token=nonce) == first
    assert _claim(client, claim_token=secrets.token_urlsafe(32))["job"] is None
    assert client.post(
        f"/worker/{job_id}/heartbeat",
        json={"lease_token": nonce, "stage": "preparing"},
        headers=_headers("wa"),
    ).is_success
    assert _claim(client, claim_token=nonce)["job"] is None


def test_cancel_wins_race_with_late_success_and_retry(client):
    job_id = _submit(client)["id"]
    token = _claim(client)["lease_token"]
    assert client.post(f"/jobs/{job_id}/cancel", headers=_headers("a")).is_success
    for _ in range(2):
        resp = client.post(
            f"/worker/{job_id}/finish",
            json={"lease_token": token, "status": "succeeded"},
            headers=_headers("wa"),
        )
        assert resp.json()["status"] == "cancelled"
