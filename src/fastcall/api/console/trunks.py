from fastapi import APIRouter, Depends
from pydantic import Field, SecretStr

from fastcall.api.console.auth import (
    ConsoleSession,
    console_owner_session,
    console_owner_write_session,
    console_session,
)
from fastcall.api.dependencies import get_secret_codec, get_uow
from fastcall.api.requests import RequestModel
from fastcall.application.trunk_admin import TrunkAdminUseCase


router = APIRouter(prefix="/console/api/v1")


class TrunkRequest(RequestModel):
    code: str | None = Field(default=None, max_length=64)
    display_name: str = Field(min_length=1, max_length=255)
    provider: str = Field(default="unspecified", max_length=128)
    destination_prefix: str = Field(pattern=r"^[0-9]{1,15}$")
    max_concurrent_calls: int = Field(ge=1)
    calls_per_minute: int = Field(ge=1)
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=5060, ge=1, le=65535)
    transport: str = Field(default="udp")
    register: bool = True
    sip_username: str = Field(default="", max_length=255)
    from_user: str = Field(default="", max_length=255)
    caller_id_in_from: bool = False
    outbound_plus_replacement: str = Field(default="", max_length=4)
    password: SecretStr | None = Field(default=None, max_length=255)


class TrunkUpdateRequest(RequestModel):
    display_name: str | None = None
    provider: str | None = None
    destination_prefix: str | None = None
    admin_status: str | None = None
    max_concurrent_calls: int | None = Field(default=None, ge=1)
    calls_per_minute: int | None = Field(default=None, ge=1)
    host: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    transport: str | None = None
    register: bool | None = None
    sip_username: str | None = None
    from_user: str | None = None
    caller_id_in_from: bool | None = None
    outbound_plus_replacement: str | None = None
    password: SecretStr | None = Field(default=None, max_length=255)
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
    secret_codec=Depends(get_secret_codec),
):
    data = payload.model_dump(exclude={"password"})
    if payload.password is not None:
        data["password"] = payload.password.get_secret_value()
    return TrunkAdminUseCase(uow, session.scope, secret_codec=secret_codec).create_trunk(
        data, session.actor
    )


@router.put("/trunks/{trunk_id}")
def update_trunk(
    trunk_id: str, payload: TrunkUpdateRequest, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_owner_write_session),
    secret_codec=Depends(get_secret_codec),
):
    values = payload.model_dump(
        exclude={"expected_state_version", "password"}, exclude_none=True
    )
    if payload.password is not None:
        values["password"] = payload.password.get_secret_value()
    return TrunkAdminUseCase(uow, session.scope, secret_codec=secret_codec).update_trunk(
        trunk_id, values, payload.expected_state_version, session.actor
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
        grant_id, values, payload.expected_state_version, session.actor
    )


@router.get("/tenant-grants")
def list_tenant_grants(
    uow=Depends(get_uow), session: ConsoleSession = Depends(console_session)
):
    return {"items": TrunkAdminUseCase(uow, session.scope).list_grants(session.tenant_id)}
