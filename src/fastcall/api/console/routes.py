from fastapi import APIRouter, Depends, Query, Request

from fastcall.api.console.auth import (
    ConsoleSession,
    LoginRequest,
    TenantSwitchRequest,
    console_session,
    console_admin_write_session,
    console_owner_write_session,
    login_response,
    logout_response,
    switch_tenant_response,
)
from fastcall.api.dependencies import get_uow
from fastcall.api.requests import (
    AppQuotaRequest,
    CreateAppRequest,
    CreateTenantRequest,
    DraftRequest,
    DuplicateAppRequest,
    EnabledRequest,
    PublishRequest,
    RevisionRequest,
    RollbackRequest,
    TenantStatusRequest,
)
from fastcall.application.publication import PublicationUseCase
from fastcall.application.robot_apps import RobotAppsUseCase
from fastcall.application.tenant_admin import TenantAdminUseCase
from fastcall.application.validation import ValidateConfigUseCase


router = APIRouter(prefix="/console/api/v1")


def validator(request):
    return ValidateConfigUseCase(request.app.state.catalog)


@router.post("/login")
def login(payload: LoginRequest, request: Request):
    return login_response(payload, request)


@router.post("/tenant-switch")
def tenant_switch(payload: TenantSwitchRequest, request: Request):
    return switch_tenant_response(payload, request)


@router.post("/logout")
def logout(request: Request):
    return logout_response(request)


@router.get("/session")
def session(request: Request, session: ConsoleSession = Depends(console_session)):
    return {
        "actor_id": session.actor,
        "csrf_token": session.csrf_token,
        "role": session.role,
        "display_name": session.display_name,
        "organization_id": session.organization_id,
        "tenant_id": session.tenant_id,
    }


@router.get("/tenants")
def tenants(
    search: str | None = Query(default=None, max_length=255),
    status: str | None = None,
    cursor: str | None = None,
    limit: int | None = Query(default=None, ge=1, le=100),
    uow=Depends(get_uow), session: ConsoleSession = Depends(console_session),
):
    if any(value is not None for value in (search, status, cursor, limit)):
        return TenantAdminUseCase(uow, session.scope).browse_tenants(
            session.user_id, session.role, search or "", status if status is not None else "all", cursor, limit or 20
        )
    if session.role == "owner":
        items = uow.tenants.list_organization_tenants(session.organization_id)
    else:
        items = uow.tenants.list_active_user_tenants(session.user_id)
    return {"items": [
        {
            "tenant_id": tenant.id, "code": tenant.code, "name": tenant.name,
            "status": tenant.status,
        }
        for tenant in items
    ]}


@router.post("/tenants", status_code=201)
def create_tenant(
    payload: CreateTenantRequest, request: Request, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_owner_write_session),
):
    settings = request.app.state.settings
    return TenantAdminUseCase(uow, session.scope).create_tenant(
        None, payload.name, session.actor, settings.tenant_creation_mode,
        settings.app_env, settings.tenant_allowlist,
    )


@router.put("/tenants/{tenant_id}/status")
def set_tenant_status(
    tenant_id: str, payload: TenantStatusRequest, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_owner_write_session),
):
    return TenantAdminUseCase(uow, session.scope).set_tenant_status(
        tenant_id, payload.status, session.actor
    )


@router.get("/capabilities/runtime-profiles")
def capabilities(request: Request, session=Depends(console_session)):
    return request.app.state.catalog.data


@router.get("/robot-apps")
def list_apps(
    search: str | None = Query(default=None, max_length=255),
    status: str | None = None,
    cursor: str | None = None,
    limit: int | None = Query(default=None, ge=1, le=100),
    uow=Depends(get_uow), session=Depends(console_session),
):
    use_case = RobotAppsUseCase(uow, session.scope)
    if any(value is not None for value in (search, status, cursor, limit)):
        return use_case.browse(search or "", status if status is not None else "all", cursor, limit or 12)
    return {"items": use_case.list()}


@router.post("/robot-apps", status_code=201)
def create_app(payload: CreateAppRequest, uow=Depends(get_uow), session=Depends(console_admin_write_session)):
    return RobotAppsUseCase(uow, session.scope).create(payload.app_code, payload.name, payload.config, session.actor)


@router.post("/robot-apps/{app_id}/duplicate", status_code=201)
def duplicate_app(app_id: str, payload: DuplicateAppRequest | None = None, uow=Depends(get_uow), session=Depends(console_admin_write_session)):
    name = payload.name if payload is not None else None
    return RobotAppsUseCase(uow, session.scope).duplicate(app_id, name, session.actor)


@router.get("/robot-apps/{app_id}")
def get_app(app_id: str, uow=Depends(get_uow), session=Depends(console_session)):
    return RobotAppsUseCase(uow, session.scope).get(app_id)


@router.put("/robot-apps/{app_id}/draft")
def update_draft(app_id: str, payload: DraftRequest, uow=Depends(get_uow), session=Depends(console_admin_write_session)):
    return RobotAppsUseCase(uow, session.scope).update_draft(app_id, payload.draft_revision, payload.config, session.actor)


@router.put("/robot-apps/{app_id}/quota")
def update_quota(app_id: str, payload: AppQuotaRequest, uow=Depends(get_uow), session=Depends(console_admin_write_session)):
    return RobotAppsUseCase(uow, session.scope).update_quota(
        app_id, payload.max_concurrent_calls, payload.calls_per_minute,
        payload.expected_quota_version, session.actor,
    )


@router.put("/robot-apps/{app_id}/enabled")
def set_enabled(app_id: str, payload: EnabledRequest, uow=Depends(get_uow), session=Depends(console_admin_write_session)):
    return RobotAppsUseCase(uow, session.scope).set_enabled(app_id, payload.enabled, session.actor)


@router.post("/robot-apps/{app_id}/validate")
def validate(app_id: str, payload: RevisionRequest, request: Request, uow=Depends(get_uow), session=Depends(console_admin_write_session)):
    return RobotAppsUseCase(uow, session.scope).validate(app_id, payload.draft_revision, validator(request))


@router.post("/robot-apps/{app_id}/publish")
def publish(app_id: str, payload: PublishRequest, request: Request, uow=Depends(get_uow), session=Depends(console_admin_write_session)):
    return PublicationUseCase(uow, validator(request), session.scope).publish(
        app_id, payload.draft_revision, payload.config_hash, session.actor
    )


@router.get("/robot-apps/{app_id}/versions")
def versions(app_id: str, uow=Depends(get_uow), session=Depends(console_session)):
    return {"items": PublicationUseCase(uow, None, session.scope).list_versions(app_id)}


@router.get("/robot-apps/{app_id}/versions/{version_id}")
def version(app_id: str, version_id: str, uow=Depends(get_uow), session=Depends(console_session)):
    return PublicationUseCase(uow, None, session.scope).get_version(app_id, version_id)


@router.get("/robot-apps/{app_id}/diff")
def diff(app_id: str, from_version: int = Query(alias="from", ge=1), to_version: int = Query(alias="to", ge=1), uow=Depends(get_uow), session=Depends(console_session)):
    return PublicationUseCase(uow, None, session.scope).diff(app_id, from_version, to_version)


@router.post("/robot-apps/{app_id}/rollback")
def rollback(app_id: str, payload: RollbackRequest, uow=Depends(get_uow), session=Depends(console_admin_write_session)):
    return PublicationUseCase(uow, None, session.scope).rollback(app_id, payload.robot_app_version_id, session.actor)
