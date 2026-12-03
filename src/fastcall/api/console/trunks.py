from fastapi import APIRouter, Depends
from pydantic import Field

from fastcall.api.console.auth import (
    ConsoleSession,
    console_owner_session,
    console_owner_write_session,
    console_session,
)
from fastcall.api.dependencies import get_uow
from fastcall.api.requests import RequestModel
from fastcall.application.trunk_admin import TrunkAdminUseCase


router = APIRouter(prefix="/console/api/v1")


class TrunkRequest(RequestModel):
    code: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=255)
    provider: str = Field(default="unspecified", max_length=128)
    destination_prefix: str = Field(pattern=r"^[0-9]+$")
    max_concurrent_calls: int = Field(ge=1)
    calls_per_minute: int = Field(ge=1)


class TrunkUpdateRequest(RequestModel):
    display_name: str | None = None
    provider: str | None = None
    destination_prefix: str | None = None
    admin_status: str | None = None
    max_concurrent_calls: int | None = Field(default=None, ge=1)
    calls_per_minute: int | None = Field(default=None, ge=1)
    expected_state_version: int = Field(ge=1)


class GrantRequest(RequestModel):
    tenant_id: str
    max_concurrent_calls: int = Field(ge=1)
    calls_per_minute: int = Field(ge=1)


class GrantUpdateRequest(RequestModel):
    status: str | None = None
    max_concurrent_calls: int | None = Field(default=None, ge=1)
    calls_per_minute: int | None = Field(default=None, ge=1)
    expected_state_version: int = Field(ge=1)


@router.get("/trunks")
def list_trunks(
    uow=Depends(get_uow), session: ConsoleSession = Depends(console_owner_session)
):
    return {"items": TrunkAdminUseCase(uow, session.scope).list_trunks()}


@router.post("/trunks", status_code=201)
def create_trunk(
    payload: TrunkRequest, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_owner_write_session),
):
    return TrunkAdminUseCase(uow, session.scope).create_trunk(
        payload.model_dump(), session.actor
    )


@router.put("/trunks/{trunk_id}")
def update_trunk(
    trunk_id: str, payload: TrunkUpdateRequest, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_owner_write_session),
):
    values = payload.model_dump(exclude={"expected_state_version"}, exclude_none=True)
    return TrunkAdminUseCase(uow, session.scope).update_trunk(
        trunk_id, values, payload.expected_state_version
    )


@router.get("/grants")
def list_grants(
    uow=Depends(get_uow), session: ConsoleSession = Depends(console_owner_session)
):
    return {"items": TrunkAdminUseCase(uow, session.scope).list_grants()}


@router.post("/trunks/{trunk_id}/grants", status_code=201)
def create_grant(
    trunk_id: str, payload: GrantRequest, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_owner_write_session),
):
    return TrunkAdminUseCase(uow, session.scope).create_grant(
        trunk_id, payload.tenant_id, payload.model_dump(exclude={"tenant_id"}), session.actor
    )


@router.put("/grants/{grant_id}")
def update_grant(
    grant_id: str, payload: GrantUpdateRequest, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_owner_write_session),
):
    values = payload.model_dump(exclude={"expected_state_version"}, exclude_none=True)
    return TrunkAdminUseCase(uow, session.scope).update_grant(
        grant_id, values, payload.expected_state_version
    )


@router.get("/tenant-grants")
def list_tenant_grants(
    uow=Depends(get_uow), session: ConsoleSession = Depends(console_session)
):
    return {"items": TrunkAdminUseCase(uow, session.scope).list_grants(session.tenant_id)}
