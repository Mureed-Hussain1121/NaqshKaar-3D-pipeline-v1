"""FastAPI dependencies: API-key authentication, storage, and the client that fetches pictures."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import timedelta

import httpx
from fastapi import Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_db
from naqshkaar_dashboard.models import ApiKey
from naqshkaar_dashboard.security import hash_key
from naqshkaar_dashboard.services.jobs import now_utc
from naqshkaar_dashboard.storage import Storage, get_storage

_TOUCH_EVERY = timedelta(seconds=60)  # workers poll every few seconds; do not write on each poll


def require_key(scope: str) -> Callable[..., ApiKey]:
    """A key of exactly this scope. Worker keys cannot administer; admin keys cannot pose as workers."""

    def dependency(
        x_api_key: str | None = Header(default=None), db: Session = Depends(get_db)
    ) -> ApiKey:
        if not x_api_key:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing X-API-Key header")
        key = db.scalar(select(ApiKey).where(ApiKey.key_hash == hash_key(x_api_key)))
        if key is None or key.revoked_at is not None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Unknown or revoked API key")
        if key.scope != scope:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, f"This key has scope '{key.scope}'; '{scope}' is needed"
            )
        now = now_utc()
        if key.last_used_at is None or now - key.last_used_at > _TOUCH_EVERY:
            key.last_used_at = now
            db.commit()
        return key

    return dependency


def storage_dep() -> Storage:
    return get_storage()


def image_client() -> Iterator[httpx.Client]:
    settings = get_settings()
    with httpx.Client(
        headers={"User-Agent": settings.image_user_agent},
        timeout=settings.image_timeout_seconds,
        follow_redirects=True,
    ) as client:
        yield client
