"""Signing the web UI in and out with an admin key."""

from __future__ import annotations

import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from naqshkaar_dashboard.config import get_settings
from naqshkaar_dashboard.db import get_db
from naqshkaar_dashboard.deps import SESSION_COOKIE, require_admin
from naqshkaar_dashboard.models import ApiKey, DashboardSession
from naqshkaar_dashboard.security import hash_key
from naqshkaar_dashboard.services.jobs import now_utc

router = APIRouter(prefix="/api/session", tags=["session"])


class SignIn(BaseModel):
    key: str = Field(min_length=1, max_length=200)


@router.post("")
def sign_in(body: SignIn, request: Request, response: Response, db: Session = Depends(get_db)):
    key = db.scalar(select(ApiKey).where(ApiKey.key_hash == hash_key(body.key.strip())))
    if key is None or key.revoked_at is not None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "That key is not valid, or it was revoked")
    if key.scope != "admin":
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "That is a worker key. Sign in with an admin key."
        )
    days = get_settings().session_days
    now = now_utc()
    token = secrets.token_urlsafe(32)
    db.execute(delete(DashboardSession).where(DashboardSession.expires_at <= now))  # tidy up
    db.add(
        DashboardSession(
            token_hash=hash_key(token), api_key_id=key.id, expires_at=now + timedelta(days=days)
        )
    )
    key.last_used_at = now
    db.commit()
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=days * 86_400,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        path="/",
    )
    return {"name": key.name}


@router.get("")
def who_am_i(request: Request, db: Session = Depends(get_db)):
    """Who is signed in on this browser. Not being signed in is an answer, not an error, so this
    returns {"name": null} rather than 401 (the sign-in page asks this on every visit)."""
    try:
        key = require_admin(request, request.headers.get("X-API-Key"), db)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            return {"name": None}
        raise
    return {"name": key.name}


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
def sign_out(request: Request, db: Session = Depends(get_db)) -> Response:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        db.execute(delete(DashboardSession).where(DashboardSession.token_hash == hash_key(token)))
        db.commit()
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response
