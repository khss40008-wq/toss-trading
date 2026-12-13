"""Local administrator session and CSRF boundary."""

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.engine import Engine

from toss_trading.adapters.persistence.models import admin_session, admin_user
from toss_trading.admin import PASSWORD_HASHER
from toss_trading.application.audit import record_admin_event
from toss_trading.application.settings import Settings

SESSION_SECONDS = 12 * 60 * 60
PRE_CSRF_SECONDS = 10 * 60
MAX_FAILED_LOGINS = 5
LOGIN_WINDOW_SECONDS = 60


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginLimiter:
    def __init__(self) -> None:
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def reserve_attempt(self, source: str) -> bool:
        with self._lock:
            now = time.monotonic()
            attempts = self._failures[source]
            while attempts and now - attempts[0] >= LOGIN_WINDOW_SECONDS:
                attempts.popleft()
            if len(attempts) >= MAX_FAILED_LOGINS:
                return False
            attempts.append(now)
            return True


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _same_secret(left: str | None, right: str | None) -> bool:
    return bool(left and right and hmac.compare_digest(left, right))


def require_admin_mutation(request: Request) -> tuple[object, str]:
    """Reusable dependency for every future authenticated state change."""
    return request.app.state.auth_guard(request)


def require_admin(request: Request) -> tuple[object, str]:
    return request.app.state.auth_reader(request)

def install_auth_routes(router: APIRouter, engine: Engine, settings: Settings):
    limiter = LoginLimiter()
    dummy_hash = PASSWORD_HASHER.hash(secrets.token_urlsafe(32))

    def require_origin(request: Request) -> None:
        if request.headers.get("origin") != settings.allowed_origin:
            raise HTTPException(status_code=403, detail="invalid request origin")

    def current_admin(request: Request) -> tuple[object, str]:
        token = request.cookies.get("admin_session")
        if not token:
            raise HTTPException(status_code=401, detail="authentication required")
        now = datetime.now(timezone.utc)
        with engine.connect() as conn:
            row = conn.execute(
                select(admin_session.c.id, admin_user.c.username)
                .join(admin_user, admin_session.c.user_id == admin_user.c.id)
                .where(admin_session.c.token_hash == _digest(token))
                .where(admin_session.c.revoked_at.is_(None))
                .where(admin_session.c.expires_at > now)
                .where(admin_user.c.disabled_at.is_(None))
            ).one_or_none()
        if row is None:
            raise HTTPException(status_code=401, detail="authentication required")
        return row.id, row.username

    def guard_mutation(request: Request) -> tuple[object, str]:
        identity = current_admin(request)
        require_origin(request)
        if not _same_secret(request.cookies.get("auth_csrf"), request.headers.get("x-csrf-token")):
            raise HTTPException(status_code=403, detail="invalid csrf token")
        return identity

    @router.get("/session/csrf")
    def issue_csrf(request: Request, response: Response) -> dict[str, str]:
        token = secrets.token_urlsafe(32)
        authenticated = bool(request.cookies.get("admin_session"))
        if authenticated:
            try:
                current_admin(request)
            except HTTPException as exc:
                if exc.status_code != 401:
                    raise
                authenticated = False
                response.delete_cookie("admin_session", path="/api/v1")
                response.delete_cookie("auth_csrf", path="/api/v1")
        cookie_name = "auth_csrf" if authenticated else "pre_csrf"
        response.set_cookie(
            cookie_name, token, httponly=True, secure=settings.secure_cookies,
            samesite="strict", max_age=SESSION_SECONDS if authenticated else PRE_CSRF_SECONDS,
            path="/api/v1" if authenticated else "/api/v1/session",
        )
        return {"csrf_token": token}

    @router.post("/session")
    def login(body: LoginRequest, request: Request, response: Response) -> dict[str, str]:
        require_origin(request)
        if not _same_secret(request.cookies.get("pre_csrf"), request.headers.get("x-csrf-token")):
            raise HTTPException(status_code=403, detail="invalid csrf token")
        source = request.client.host if request.client else "unknown"
        if not limiter.reserve_attempt(source):
            raise HTTPException(status_code=429, detail="login temporarily limited")
        with engine.connect() as conn:
            row = conn.execute(
                select(admin_user.c.id, admin_user.c.password_hash)
                .where(admin_user.c.username == body.username)
                .where(admin_user.c.disabled_at.is_(None))
            ).one_or_none()
        stored_hash = row.password_hash if row else dummy_hash
        valid = False
        if 0 < len(body.password) <= 1024:
            try:
                valid = PASSWORD_HASHER.verify(stored_hash, body.password)
            except (VerifyMismatchError, VerificationError, InvalidHashError):
                valid = False
        if not valid or row is None:
            raise HTTPException(status_code=401, detail="invalid credentials")
        token = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        with engine.begin() as conn:
            current_hash = conn.scalar(select(admin_user.c.password_hash).where(
                admin_user.c.id == row.id, admin_user.c.disabled_at.is_(None)).with_for_update())
            if current_hash != stored_hash:
                raise HTTPException(status_code=401, detail="invalid credentials")
            conn.execute(admin_session.insert().values(
                id=uuid4(), user_id=row.id, token_hash=_digest(token),
                created_at=now, expires_at=now + timedelta(seconds=SESSION_SECONDS),
            ))
            record_admin_event(conn, "ADMIN_LOGIN", row.id)
        response.set_cookie(
            "admin_session", token, httponly=True, secure=settings.secure_cookies,
            samesite="strict", max_age=SESSION_SECONDS, path="/api/v1",
        )
        response.set_cookie(
            "auth_csrf", csrf_token, httponly=True, secure=settings.secure_cookies,
            samesite="strict", max_age=SESSION_SECONDS, path="/api/v1",
        )
        response.delete_cookie("pre_csrf", path="/api/v1/session")
        return {"username": body.username, "csrf_token": csrf_token}

    @router.get("/session")
    def get_session(request: Request) -> dict[str, str]:
        _, username = current_admin(request)
        return {"username": username}

    @router.delete("/session", status_code=204)
    def logout(request: Request, response: Response) -> None:
        session_id, _ = guard_mutation(request)
        with engine.begin() as conn:
            conn.execute(
                update(admin_session)
                .where(admin_session.c.id == session_id)
                .where(admin_session.c.revoked_at.is_(None))
                .values(revoked_at=datetime.now(timezone.utc))
            )
            record_admin_event(conn, "ADMIN_LOGOUT", session_id)
        response.delete_cookie("admin_session", path="/api/v1")
        response.delete_cookie("auth_csrf", path="/api/v1")

    return guard_mutation, current_admin
