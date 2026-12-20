"""Project-scoped MCP over stdio. Never expose worker keys or the local filesystem."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from .models import Submission


def create_server(http: httpx.Client) -> MCPServer[Any]:
    server: MCPServer[Any] = MCPServer(
        "hhtools-workspace",
        instructions=(
            "Discover tasks first. Use preflight before submit. Choose a fresh request key "
            "per operation and reuse it on retries. Poll a returned job ID until terminal. "
            "For an approved link, copy the exact artifact receipt into the next source. "
            "A lost worker requires operator intervention. Do not resubmit lost work."
        ),
        log_level="WARNING",
    )
    read = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
    write = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True)
    cancel = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True)

    def call(method: str, route: str, **kwargs: Any) -> dict[str, Any]:
        try:
            result = http.request(method, route, **kwargs)
            result.raise_for_status()
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            hints = {
                401: "renew login",
                403: "check project permissions and links",
                404: "unknown job",
                409: "request key conflict",
                422: "check task schema",
                429: "queue full, retry later",
            }
            raise ToolError(f"HTTP {status} {hints.get(status, 'request failed')}") from None
        except httpx.HTTPError:
            raise ToolError("unreachable workspace, retry with the same key") from None
        return result.json()

    def path(job_id: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise ToolError("invalid job ID")
        return "jobs/" + job_id

    @server.tool(annotations=read)
    def discover() -> dict[str, Any]:
        """List allowed tasks, option schemas, assets, solver IDs and artifact links."""
        return call("GET", "capabilities")

    def require_tool(request: Submission) -> None:
        if not any(t["kind"] == request.kind for t in discover()["tools"]):
            raise ToolError("task has no approved manifest")

    @server.tool(annotations=read)
    def preflight(request: Submission) -> dict[str, Any]:
        """Check permissions, parameters and optional parent receipt without scheduling."""
        require_tool(request)
        return call("POST", "preflight", json=request.model_dump(exclude_none=True))

    @server.tool(annotations=write)
    def submit(request: Submission, request_key: str) -> dict[str, Any]:
        """Enqueue once. Reuse the same key for the same request only."""
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:~-]{0,127}", request_key):
            raise ToolError("invalid request key")
        require_tool(request)
        return call(
            "POST",
            "jobs",
            json=request.model_dump(exclude_none=True),
            headers={"Idempotency-Key": request_key},
        )

    @server.tool(annotations=read)
    def jobs(offset: int = 0, limit: int = 20) -> dict[str, Any]:
        """List a page of project jobs with progress and artifact hashes."""
        return call("GET", "jobs", params={"offset": offset, "limit": limit})

    @server.tool(annotations=read)
    def status(job_id: str) -> dict[str, Any]:
        """Read progress, metrics, errors and immutable output receipts."""
        return call("GET", path(job_id))

    @server.tool(annotations=cancel)
    def cancel_job(job_id: str) -> dict[str, Any]:
        """Request cancellation of exactly one job. Check status until confirmed."""
        return call("POST", path(job_id) + "/cancel")

    return server


def main() -> None:
    origin = os.environ["HHTOOLS_WORKSPACE"]
    url = urlsplit(origin)
    if (
        not url.hostname
        or url.username is not None
        or url.password is not None
        or url.path not in ("", "/")
        or url.query
        or url.fragment
        or "\\" in origin
        or any(c.isspace() for c in origin)
        or not (
            url.scheme == "https" or (url.scheme == "http" and url.hostname in ("127.0.0.1", "::1"))
        )
    ):
        raise SystemExit("use an HTTPS origin or HTTP loopback")
    token = Path(os.environ["HHTOOLS_USER_TOKEN_FILE"])
    if (
        not token.is_file()
        or token.is_symlink()
        or (os.name == "posix" and token.stat().st_mode & 0o077)
    ):
        raise SystemExit("use a private user token file")
    key = token.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", key):
        raise SystemExit("invalid token file")
    with httpx.Client(
        base_url=origin.rstrip("/") + "/api/remote/v1/",
        follow_redirects=False,
        trust_env=False,
        timeout=15,
        headers={"Authorization": "Bearer " + key},
    ) as http:
        create_server(http).run("stdio")


if __name__ == "__main__":
    main()
