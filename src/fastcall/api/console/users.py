from fastapi import APIRouter, Depends
from pydantic import Field

from fastcall.api.console.auth import ConsoleSession, console_owner_session, console_owner_write_session
from fastcall.api.dependencies import get_uow
from fastcall.api.requests import RequestModel
from fastcall.application.console_users import ConsoleUsersUseCase


router = APIRouter(prefix="/console/api/v1")


class InviteRequest(RequestModel):
    email: str = Field(min_length=3, max_length=255)
    display_name: str = Field(min_length=1, max_length=255)
    role: str


class RoleRequest(RequestModel):
    role: str


class StatusRequest(RequestModel):
    status: str


@router.get("/users")
def list_users(uow=Depends(get_uow), session: ConsoleSession = Depends(console_owner_session)):
    return {"items": ConsoleUsersUseCase(uow).list_users()}


@router.post("/users/invite", status_code=201)
def invite_user(payload: InviteRequest, uow=Depends(get_uow), session: ConsoleSession = Depends(console_owner_write_session)):
    return ConsoleUsersUseCase(uow).invite(payload.email, payload.display_name, payload.role, session.actor)


@router.put("/users/{user_id}/role")
def change_role(user_id: str, payload: RoleRequest, uow=Depends(get_uow), session: ConsoleSession = Depends(console_owner_write_session)):
    return ConsoleUsersUseCase(uow).change_role(user_id, payload.role, session.actor)


@router.put("/users/{user_id}/status")
def set_status(user_id: str, payload: StatusRequest, uow=Depends(get_uow), session: ConsoleSession = Depends(console_owner_write_session)):
    return ConsoleUsersUseCase(uow).set_status(user_id, payload.status, session.actor)


@router.post("/users/{user_id}/password-reset")
def reset_password(user_id: str, uow=Depends(get_uow), session: ConsoleSession = Depends(console_owner_write_session)):
    return ConsoleUsersUseCase(uow).reset_password(user_id, session.actor)
