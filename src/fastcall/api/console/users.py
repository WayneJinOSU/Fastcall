from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field

from fastcall.api.console.auth import (
    ConsoleSession, console_admin_session, console_admin_write_session,
    console_owner_session, console_owner_write_session,
)
from fastcall.api.dependencies import get_uow
from fastcall.api.requests import RequestModel
from fastcall.application.console_users import ConsoleUsersUseCase
from fastcall.application.tenant_admin import TenantAdminUseCase
from fastcall_core.domain.tenancy import TenantScope


router = APIRouter(prefix="/console/api/v1")


class InviteRequest(RequestModel):
    email: str = Field(min_length=3, max_length=255)
    display_name: str = Field(min_length=1, max_length=255)
    role: str = "viewer"


class CreateTenantAccountRequest(RequestModel):
    email: str = Field(min_length=3, max_length=255)
    display_name: str = Field(min_length=1, max_length=255)
    role: str


class TenantAssignmentRequest(RequestModel):
    tenant_id: str
    role: str


class RoleRequest(RequestModel):
    role: str


class AddTenantMemberRequest(RequestModel):
    user_id: str | None = None
    email: str | None = None
    role: str


class StatusRequest(RequestModel):
    status: str


@router.get("/users")
def list_users(
    request: Request,
    search: str | None = Query(default=None, max_length=255),
    status: str | None = None,
    cursor: str | None = None,
    limit: int | None = Query(default=None, ge=1, le=100),
    uow=Depends(get_uow), session: ConsoleSession = Depends(console_owner_session),
):
    organization_id = (
        session.organization_id if request.app.state.settings.tenant_rbac_enabled else None
    )
    use_case = ConsoleUsersUseCase(uow, organization_id=organization_id)
    if any(value is not None for value in (search, status, cursor, limit)):
        return use_case.browse_users(search or "", status if status is not None else "all", cursor, limit or 20)
    return {"items": use_case.list_users()}


@router.post("/users", status_code=201)
def create_user(
    payload: InviteRequest, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_owner_write_session),
):
    return ConsoleUsersUseCase(uow).create_user(
        payload.email, payload.display_name, payload.role, session.actor
    )


@router.post("/tenants/{tenant_id}/accounts", status_code=201)
def create_tenant_account(
    tenant_id: str, payload: CreateTenantAccountRequest, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_owner_write_session),
):
    scope = TenantScope(session.organization_id, tenant_id)
    return TenantAdminUseCase(uow, scope).create_account_and_assign(
        payload.email, payload.display_name, payload.role, session.actor
    )


@router.put("/users/{user_id}/tenant-membership")
def assign_tenant_membership(
    user_id: str, payload: TenantAssignmentRequest, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_owner_write_session),
):
    return TenantAdminUseCase(uow, session.scope).transfer_membership(
        user_id, payload.tenant_id, payload.role, session.actor
    )


@router.post("/users/invite", status_code=201)
def invite_user(payload: InviteRequest, uow=Depends(get_uow), session: ConsoleSession = Depends(console_owner_write_session)):
    return ConsoleUsersUseCase(uow).invite(payload.email, payload.display_name, payload.role, session.actor)


@router.put("/users/{user_id}/role")
def change_role(user_id: str, payload: RoleRequest, request: Request, uow=Depends(get_uow), session: ConsoleSession = Depends(console_owner_write_session)):
    organization_id = (
        session.organization_id if request.app.state.settings.tenant_rbac_enabled else None
    )
    return ConsoleUsersUseCase(uow, organization_id=organization_id).change_role(
        user_id, payload.role, session.actor
    )


@router.put("/users/{user_id}/status")
def set_status(user_id: str, payload: StatusRequest, request: Request, uow=Depends(get_uow), session: ConsoleSession = Depends(console_owner_write_session)):
    organization_id = (
        session.organization_id if request.app.state.settings.tenant_rbac_enabled else None
    )
    return ConsoleUsersUseCase(uow, organization_id=organization_id).set_status(
        user_id, payload.status, session.actor
    )


@router.post("/users/{user_id}/password-reset")
def reset_password(user_id: str, uow=Depends(get_uow), session: ConsoleSession = Depends(console_owner_write_session)):
    return ConsoleUsersUseCase(uow).reset_password(user_id, session.actor)


@router.get("/tenant-member-candidates")
def list_tenant_member_candidates(
    query: str | None = None, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_admin_session),
):
    return {"items": TenantAdminUseCase(uow, session.scope).list_member_candidates(query)}


@router.get("/tenant-members")
def list_tenant_members(
    uow=Depends(get_uow), session: ConsoleSession = Depends(console_admin_session)
):
    return {"items": TenantAdminUseCase(uow, session.scope).list_members()}


@router.post("/tenant-members", status_code=201)
def add_tenant_member(
    payload: AddTenantMemberRequest, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_admin_write_session),
):
    return TenantAdminUseCase(uow, session.scope).add_member(
        payload.user_id, payload.role, session.actor, payload.email
    )


@router.put("/tenant-members/{user_id}/role")
def change_tenant_member_role(
    user_id: str, payload: RoleRequest, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_admin_write_session),
):
    return TenantAdminUseCase(uow, session.scope).change_role(
        user_id, payload.role, session.actor
    )


@router.put("/tenant-members/{user_id}/status")
def set_tenant_member_status(
    user_id: str, payload: StatusRequest, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_admin_write_session),
):
    return TenantAdminUseCase(uow, session.scope).set_status(
        user_id, payload.status, session.actor
    )


@router.get("/organization-owners")
def list_organization_owners(
    uow=Depends(get_uow), session: ConsoleSession = Depends(console_owner_session)
):
    return {"items": TenantAdminUseCase(uow, session.scope).list_organization_owners()}


@router.post("/organization-owners/{user_id}")
def assign_organization_owner(
    user_id: str, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_owner_write_session),
):
    return TenantAdminUseCase(uow, session.scope).assign_organization_owner(
        user_id, session.actor
    )


@router.delete("/organization-owners/{user_id}")
def remove_organization_owner(
    user_id: str, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_owner_write_session),
):
    return TenantAdminUseCase(uow, session.scope).remove_organization_owner(
        user_id, session.actor
    )
