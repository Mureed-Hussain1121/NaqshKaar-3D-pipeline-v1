"""FastAPI dependencies: authentication, storage, and the client that fetches pictures.

Two ways in:
  * an API key in the X-API-Key header (workers always; scripts and tests for admin), and
  * for the web UI, a session cookie made by signing in with an admin key (routers/session.py).
A request authenticated by the cookie that CHANGES something must also send `X-Dashboard: 1`.
Another website cannot add that header, so it cannot act through a signed-in browser (CSRF); the
cookie is also SameSite=Strict, so such a request would not even carry it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import timedelta

import httpx
from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_db
from naqshkaar_dashboard.models import ApiKey, DashboardSession
from naqshkaar_dashboard.security import hash_key
from naqshkaar_dashboard.services.jobs import now_utc
from naqshkaar_dashboard.storage import Storage, get_storage
from naqshkaar_dashboard.supabase import Supabase

SESSION_COOKIE = "nqk_session"
CSRF_HEADER = "X-Dashboard"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_TOUCH_EVERY = timedelta(seconds=60)  # workers poll every few seconds; do not write on each poll


def _touch(db: Session, key: ApiKey) -> None:
    now = now_utc()
    if key.last_used_at is None or now - key.last_used_at > _TOUCH_EVERY:
        key.last_used_at = now
        db.commit()


def check_key(db: Session, raw: str, scope: str) -> ApiKey:
    key = db.scalar(select(ApiKey).where(ApiKey.key_hash == hash_key(raw)))
    if key is None or key.revoked_at is not None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Unknown or revoked API key")
    if key.scope != scope:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, f"This key has scope '{key.scope}'; '{scope}' is needed"
        )
    _touch(db, key)
    return key


def require_key(scope: str) -> Callable[..., ApiKey]:
    """A key of exactly this scope, in the header. Worker keys cannot administer; admin keys cannot
    pose as workers."""

    def dependency(
        x_api_key: str | None = Header(default=None), db: Session = Depends(get_db)
    ) -> ApiKey:
        if not x_api_key:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing X-API-Key header")
        return check_key(db, x_api_key, scope)

    return dependency


def require_admin(
    request: Request,
    x_api_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> ApiKey:
    """An admin key in the header, or a signed-in browser."""
    if x_api_key:
        return check_key(db, x_api_key, "admin")
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in first")
    row = db.execute(
        select(DashboardSession, ApiKey)
        .join(ApiKey, ApiKey.id == DashboardSession.api_key_id)
        .where(DashboardSession.token_hash == hash_key(token))
    ).first()
    if (
        row is None
        or row.DashboardSession.expires_at <= now_utc()
        or row.ApiKey.revoked_at is not None
        or row.ApiKey.scope != "admin"
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Your sign-in has ended; sign in again")
    if request.method not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != "1":
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"Missing {CSRF_HEADER} header")
    _touch(db, row.ApiKey)
    return row.ApiKey


def storage_dep() -> Storage:
    return get_storage()


def supabase_dep() -> Iterator[Supabase]:
    client = Supabase.from_settings()
    try:
        yield client
    finally:
        client.close()


def image_client() -> Iterator[httpx.Client]:
    settings = get_settings()
    with httpx.Client(
        headers={"User-Agent": settings.image_user_agent},
        timeout=settings.image_timeout_seconds,
        follow_redirects=True,
    ) as client:
        yield client
