"""The remote service accepts independent, expiring credentials per project and role."""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .models import Credential, Identity, Settings

_bearer = HTTPBearer(auto_error=False)


def token_digest(token: str) -> str:
    """Hash a high-entropy bearer token, e.g. secrets.token_urlsafe(32)."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token):
        raise ValueError("expected 32–256 URL-safe token characters")
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def authenticate(settings: Settings, token: str) -> Credential:
    try:
        digest = token_digest(token)
    except ValueError:
        digest = ""
    now = time.time()
    for item in settings.credentials:
        if hmac.compare_digest(digest, item.token_sha256) and now < item.expires_at:
            return item
    raise HTTPException(401, "invalid or expired bearer", headers={"WWW-Authenticate": "Bearer"})


def _principal(
    request: Request,
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Credential:
    unique = len(request.headers.getlist("authorization")) == 1
    token = bearer.credentials if unique and bearer else ""
    return authenticate(request.app.state.remote_settings, token)


def require_user_credential(principal: Annotated[Credential, Depends(_principal)]) -> Credential:
    if principal.role != "user":
        raise HTTPException(403, "user credential required")
    return principal


def require_user(
    principal: Annotated[Credential, Depends(require_user_credential)],
) -> Identity:
    return Identity(project=principal.project, subject=principal.subject)


def require_worker(principal: Annotated[Credential, Depends(_principal)]) -> Credential:
    if principal.role != "worker":
        raise HTTPException(403, "worker credential required")
    return principal
