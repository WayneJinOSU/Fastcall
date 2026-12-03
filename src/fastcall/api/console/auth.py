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
from fastcall_core.domain.tenancy import (
    DEFAULT_ORGANIZATION_ID,
    DEFAULT_TENANT_ID,
    TenantScope,
)


COOKIE_NAME = "fastcall_console_session"
SESSION_TTL_SECONDS = 8 * 60 * 60
DUMMY_PASSWORD_HASH = hash_password("dummy-password-for-timing")


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, populate_by_name=True)
    email: str = Field(validation_alias=AliasChoices("email", "actor_id"))
    password: str


class TenantSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    tenant_id: str


@dataclass(frozen=True)
class ConsoleSession:
    actor: str
    csrf_token: str
    user_id: str = ""
    email: str = ""
    display_name: str = ""
    role: str = "owner"
    auth_version: int = 0
    organization_id: str = DEFAULT_ORGANIZATION_ID
    tenant_id: str = DEFAULT_TENANT_ID

    @property
    def scope(self):
        return TenantScope(self.organization_id, self.tenant_id)


def _encode_part(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def _decode_part(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def create_session_token(
    user, secret: str, now=None, active_tenant_id=None, tenant_rbac_enabled=False
) -> tuple[str, str]:
    csrf = secrets.token_urlsafe(24)
    payload = {
        "v": 3 if tenant_rbac_enabled else 2,
        "sub": user.id,
        "av": user.auth_version,
        "csrf": csrf,
        "exp": int((now or time.time()) + SESSION_TTL_SECONDS),
        "nonce": secrets.token_urlsafe(12),
    }
    if tenant_rbac_enabled:
        if not active_tenant_id:
            raise ValueError("active_tenant_id is required for Tenant Session")
        payload["tenant"] = active_tenant_id
    encoded = _encode_part(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    signature = _encode_part(hmac.new(secret.encode(), encoded.encode(), hashlib.sha256).digest())
    return f"{encoded}.{signature}", csrf


def decode_session_token(token: str, secret: str, tenant_rbac_enabled=False) -> dict:
    try:
        encoded, signature = token.split(".", 1)
        expected = _encode_part(hmac.new(secret.encode(), encoded.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(signature, expected):
            raise ValueError("signature")
        payload = json.loads(_decode_part(encoded))
        if payload["exp"] <= time.time():
            raise ValueError("expired")
        expected_version = 3 if tenant_rbac_enabled else 2
        if payload.get("v") != expected_version or not payload.get("sub"):
            raise ValueError("version")
        if tenant_rbac_enabled and not payload.get("tenant"):
            raise ValueError("tenant")
        return payload
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise RobotConfigError("CONSOLE_UNAUTHORIZED", "Console session is invalid or expired")


def authenticate_token(token: str, uow, secret: str, tenant_rbac_enabled=False) -> ConsoleSession:
    payload = decode_session_token(token, secret, tenant_rbac_enabled)
    user = uow.console_users.get(payload["sub"])
    if user is None or user.status != "active" or user.auth_version != payload["av"]:
        raise RobotConfigError("CONSOLE_UNAUTHORIZED", "Console session is invalid or expired")
    if not tenant_rbac_enabled:
        return ConsoleSession(
            actor=user.id,
            csrf_token=payload["csrf"],
            user_id=user.id,
            email=user.email,
            display_name=user.display_name,
            role=user.role,
            auth_version=user.auth_version,
        )
    tenant = uow.tenants.get_tenant(payload["tenant"])
    if tenant is None or tenant.status != "active":
        raise RobotConfigError("CONSOLE_UNAUTHORIZED", "Console Tenant is unavailable")
    organization_membership = uow.tenants.get_organization_membership(
        tenant.organization_id, user.id
    )
    role = None
    if (
        organization_membership is not None
        and organization_membership.status == "active"
        and organization_membership.role == "owner"
    ):
        role = "owner"
    else:
        membership = uow.tenants.get_tenant_membership(tenant.id, user.id)
        if membership is not None and membership.status == "active":
            role = membership.role
    if role is None:
        raise RobotConfigError("CONSOLE_UNAUTHORIZED", "Console Tenant membership is inactive")
    return ConsoleSession(
        actor=user.id,
        csrf_token=payload["csrf"],
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=role,
        auth_version=user.auth_version,
        organization_id=tenant.organization_id,
        tenant_id=tenant.id,
    )


def console_session(request: Request) -> ConsoleSession:
    token = request.cookies.get(COOKIE_NAME, "")
    if not token:
        raise RobotConfigError("CONSOLE_UNAUTHORIZED", "Console login is required")
    uow = request.app.state.uow_factory()
    try:
        return authenticate_token(
            token, uow, request.app.state.settings.console_session_secret,
            request.app.state.settings.tenant_rbac_enabled,
        )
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


def console_admin_session(request: Request) -> ConsoleSession:
    session = console_session(request)
    if session.role not in ("admin", "owner"):
        raise RobotConfigError("CONSOLE_FORBIDDEN", "当前角色无此操作权限")
    return session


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
        role = user.role
        active_tenant_id = None
        organization_id = DEFAULT_ORGANIZATION_ID
        if settings.tenant_rbac_enabled:
            organization_membership = uow.tenants.get_organization_membership(
                DEFAULT_ORGANIZATION_ID, user.id
            )
            is_owner = (
                organization_membership is not None
                and organization_membership.status == "active"
                and organization_membership.role == "owner"
            )
            if is_owner:
                tenants = uow.tenants.list_active_organization_tenants(DEFAULT_ORGANIZATION_ID)
                role = "owner"
            else:
                tenants = uow.tenants.list_active_user_tenants(user.id)
                role = None
            if not tenants:
                raise RobotConfigError("NO_ACTIVE_TENANT", "账号尚未分配 Tenant，请联系 Organization owner")
            active_tenant = next(
                (tenant for tenant in tenants if tenant.id == DEFAULT_TENANT_ID), tenants[0]
            )
            active_tenant_id = active_tenant.id
            organization_id = active_tenant.organization_id
            if role is None:
                membership = uow.tenants.get_tenant_membership(active_tenant_id, user.id)
                role = membership.role
        token, csrf = create_session_token(
            user, settings.console_session_secret,
            active_tenant_id=active_tenant_id,
            tenant_rbac_enabled=settings.tenant_rbac_enabled,
        )
        response = JSONResponse({
            "actor_id": user.id,
            "csrf_token": csrf,
            "role": role,
            "display_name": user.display_name,
            "organization_id": organization_id,
            "tenant_id": active_tenant_id or DEFAULT_TENANT_ID,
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


def switch_tenant_response(payload: TenantSwitchRequest, request: Request) -> JSONResponse:
    settings = request.app.state.settings
    current = console_write_session(request, request.headers.get("x-csrf-token"))
    if not settings.tenant_rbac_enabled:
        raise RobotConfigError("CONSOLE_FORBIDDEN", "Tenant switching is not enabled")
    uow = request.app.state.uow_factory()
    try:
        user = uow.console_users.get(current.user_id)
        tenant = uow.tenants.get_tenant(payload.tenant_id)
        if user is None or tenant is None or tenant.status != "active":
            raise RobotConfigError("CONSOLE_UNAUTHORIZED", "Console Tenant is unavailable")
        organization_membership = uow.tenants.get_organization_membership(
            tenant.organization_id, user.id
        )
        is_owner = (
            organization_membership is not None
            and organization_membership.status == "active"
            and organization_membership.role == "owner"
        )
        if is_owner:
            role = "owner"
        else:
            membership = uow.tenants.get_tenant_membership(tenant.id, user.id)
            if membership is None or membership.status != "active":
                raise RobotConfigError("CONSOLE_UNAUTHORIZED", "Console Tenant membership is inactive")
            role = membership.role
        token, csrf = create_session_token(
            user, settings.console_session_secret,
            active_tenant_id=tenant.id, tenant_rbac_enabled=True,
        )
        response = JSONResponse({
            "actor_id": user.id,
            "csrf_token": csrf,
            "role": role,
            "display_name": user.display_name,
            "organization_id": tenant.organization_id,
            "tenant_id": tenant.id,
        })
        response.set_cookie(
            COOKIE_NAME, token, max_age=SESSION_TTL_SECONDS, httponly=True,
            secure=settings.app_env == "prod", samesite="lax", path="/",
        )
        return response
    finally:
        uow.close()


def logout_response(request: Request) -> JSONResponse:
    console_write_session(request, request.headers.get("x-csrf-token"))
    response = JSONResponse({"status": "logged_out"})
    response.delete_cookie(COOKIE_NAME, path="/")
    return response
