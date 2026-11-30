import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass

from fastapi import Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from pydantic import Field
from pydantic import AliasChoices

from fastcall.domain.passwords import (
    hash_password,
    normalize_email,
    verify_password,
)
from fastcall_core.domain.errors import RobotConfigError


COOKIE_NAME = "fastcall_console_session"
SESSION_TTL_SECONDS = 8 * 60 * 60
DUMMY_PASSWORD_HASH = hash_password("dummy-password-for-timing")


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, populate_by_name=True)
    email: str = Field(validation_alias=AliasChoices("email", "actor_id"))
    password: str


@dataclass(frozen=True)
class ConsoleSession:
    actor: str
    csrf_token: str
    user_id: str = ""
    email: str = ""
    display_name: str = ""
    role: str = "owner"
    auth_version: int = 0


def _encode_part(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def _decode_part(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def create_session_token(user, secret: str, now=None) -> tuple[str, str]:
    csrf = secrets.token_urlsafe(24)
    payload = {
        "v": 2,
        "sub": user.id,
        "av": user.auth_version,
        "csrf": csrf,
        "exp": int((now or time.time()) + SESSION_TTL_SECONDS),
        "nonce": secrets.token_urlsafe(12),
    }
    encoded = _encode_part(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    signature = _encode_part(hmac.new(secret.encode(), encoded.encode(), hashlib.sha256).digest())
    return f"{encoded}.{signature}", csrf


def decode_session_token(token: str, secret: str) -> dict:
    try:
        encoded, signature = token.split(".", 1)
        expected = _encode_part(hmac.new(secret.encode(), encoded.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(signature, expected):
            raise ValueError("signature")
        payload = json.loads(_decode_part(encoded))
        if payload["exp"] <= time.time():
            raise ValueError("expired")
        if payload.get("v") != 2 or not payload.get("sub"):
            raise ValueError("version")
        return payload
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise RobotConfigError("CONSOLE_UNAUTHORIZED", "Console session is invalid or expired")


def authenticate_token(token: str, uow, secret: str) -> ConsoleSession:
    payload = decode_session_token(token, secret)
    user = uow.console_users.get(payload["sub"])
    if user is None or user.status != "active" or user.auth_version != payload["av"]:
        raise RobotConfigError("CONSOLE_UNAUTHORIZED", "Console session is invalid or expired")
    return ConsoleSession(
        actor=user.id,
        csrf_token=payload["csrf"],
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        auth_version=user.auth_version,
    )


def console_session(request: Request) -> ConsoleSession:
    token = request.cookies.get(COOKIE_NAME, "")
    if not token:
        raise RobotConfigError("CONSOLE_UNAUTHORIZED", "Console login is required")
    uow = request.app.state.uow_factory()
    try:
        return authenticate_token(token, uow, request.app.state.settings.console_session_secret)
    finally:
        uow.close()


def console_write_session(
    request: Request,
    x_csrf_token: str | None = Header(default=None),
) -> ConsoleSession:
    session = console_session(request)
    if not x_csrf_token or not hmac.compare_digest(x_csrf_token, session.csrf_token):
        raise RobotConfigError("CONSOLE_CSRF_FAILED", "CSRF token is invalid")
    return session


def _role_write_session(request: Request, allowed):
    session = console_write_session(request, request.headers.get("x-csrf-token"))
    if session.role not in allowed:
        raise RobotConfigError("CONSOLE_FORBIDDEN", "当前角色无此操作权限")
    return session


def console_operator_write_session(request: Request) -> ConsoleSession:
    return _role_write_session(request, ("operator", "admin", "owner"))


def console_admin_write_session(request: Request) -> ConsoleSession:
    return _role_write_session(request, ("admin", "owner"))


def console_owner_write_session(request: Request) -> ConsoleSession:
    return _role_write_session(request, ("owner",))


def console_owner_session(request: Request) -> ConsoleSession:
    session = console_session(request)
    if session.role != "owner":
        raise RobotConfigError("CONSOLE_FORBIDDEN", "当前角色无此操作权限")
    return session


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def login_response(payload: LoginRequest, request: Request) -> JSONResponse:
    settings = request.app.state.settings
    uow = request.app.state.uow_factory()
    try:
        email = normalize_email(payload.email)
        limiter = request.app.state.login_rate_limiter
        key = f"{_client_ip(request)}|{email}"
        limiter.attempt(key)
        user = uow.console_users.get_by_email(email)
        encoded = user.password_hash if user is not None else DUMMY_PASSWORD_HASH
        password_valid = verify_password(payload.password, encoded)
        if user is None or not password_valid or user.status != "active":
            from fastcall.application.console_users import ConsoleUsersUseCase
            ConsoleUsersUseCase(uow).audit_login_failure(email, user.id if user else "system")
            raise RobotConfigError("CONSOLE_UNAUTHORIZED", "账号或密码错误")
        limiter.reset(key)
        token, csrf = create_session_token(user, settings.console_session_secret)
        response = JSONResponse({
            "actor_id": user.id,
            "csrf_token": csrf,
            "role": user.role,
            "display_name": user.display_name,
        })
        response.set_cookie(
            COOKIE_NAME,
            token,
            max_age=SESSION_TTL_SECONDS,
            httponly=True,
            secure=settings.app_env == "prod",
            samesite="lax",
            path="/",
        )
        return response
    finally:
        uow.close()


def logout_response(request: Request) -> JSONResponse:
    console_write_session(request, request.headers.get("x-csrf-token"))
    response = JSONResponse({"status": "logged_out"})
    response.delete_cookie(COOKIE_NAME, path="/")
    return response
