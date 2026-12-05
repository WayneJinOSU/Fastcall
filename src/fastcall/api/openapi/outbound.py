import datetime

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import Field, model_validator

from fastcall.api.dependencies import (
    get_secret_codec,
    get_uow,
    openapi_auth,
)
from fastcall.api.requests import RequestModel
from fastcall.application.outbound_queries import OutboundQueryUseCase
from fastcall.application.outbound_tasks import OutboundTasksUseCase
from fastcall.application.task_control import CancelTaskUseCase


router = APIRouter(prefix="/openapi/v1", tags=["outbound-openapi"])
auth = Depends(openapi_auth)


class TaskPutRequest(RequestModel):
    name: str = Field(min_length=1, max_length=255)
    robot_code: str = Field(min_length=1, max_length=128)
    timezone: str = "UTC"
    default_country_code: str = Field(pattern=r"^[0-9]{1,4}$")
    scheduled_start_at: datetime.datetime | None = None
    scheduled_end_at: datetime.datetime | None = None
    calling_windows: list = Field(default_factory=list)
    excluded_dates: list = Field(default_factory=list)
    max_concurrent_calls: int | None = Field(default=None, ge=1, le=10000)
    calls_per_minute: int | None = Field(default=None, ge=1, le=10000)
    retry_policy: dict

    @model_validator(mode="after")
    def validate_quota_fields(self):
        present = {"max_concurrent_calls", "calls_per_minute"}.intersection(
            self.model_fields_set
        )
        if len(present) == 1:
            raise ValueError("Task quota fields must be provided together")
        if len(present) == 2 and (
            self.max_concurrent_calls is None or self.calls_per_minute is None
        ):
            raise ValueError("Explicit null is not supported for Task quota")
        return self


class ContactItem(RequestModel):
    customer_contact_id: str = Field(min_length=1, max_length=128)
    phone: str = Field(min_length=1, max_length=32)
    variables: dict = Field(default_factory=dict)


class ImportContactsRequest(RequestModel):
    contacts: list[ContactItem] = Field(min_length=1, max_length=500)


class StateVersionRequest(RequestModel):
    expected_state_version: int = Field(ge=1)


class CancelRequest(StateVersionRequest):
    hangup_active: bool = True


def _tasks(uow, codec, request: Request, scope):
    return OutboundTasksUseCase(
        uow, codec, request.app.state.phone_hmac,
        sip_enabled=request.app.state.settings.sip_enabled,
        scope=scope,
        require_webhook_credentials=request.app.state.settings.tenant_rbac_enabled,
    )


@router.put("/outbound-tasks/{customer_task_id}")
def create_task(
    customer_task_id: str = Path(min_length=1, max_length=128),
    data: TaskPutRequest = None, request: Request = None,
    uow=Depends(get_uow), codec=Depends(get_secret_codec), scope=auth,
):
    values = data.model_dump()
    values["quota_mode"] = (
        "task"
        if "max_concurrent_calls" in data.model_fields_set
        else "app"
    )
    return _tasks(uow, codec, request, scope).create(customer_task_id, values)


@router.post("/outbound-tasks/{task_id}/contacts")
def import_contacts(task_id: str, data: ImportContactsRequest, request: Request, uow=Depends(get_uow), codec=Depends(get_secret_codec), scope=auth):
    return _tasks(uow, codec, request, scope).import_contacts(task_id, [item.model_dump() for item in data.contacts])


@router.get("/outbound-tasks/{task_id}")
def get_task(task_id: str, uow=Depends(get_uow), scope=auth):
    return OutboundTasksUseCase(uow, None, None, scope=scope).get(task_id)


@router.post("/outbound-tasks/{task_id}/start")
def start_task(task_id: str, data: StateVersionRequest, request: Request, uow=Depends(get_uow), codec=Depends(get_secret_codec), scope=auth):
    return _tasks(uow, codec, request, scope).start(task_id, data.expected_state_version)


@router.post("/outbound-tasks/{task_id}/pause")
def pause_task(task_id: str, data: StateVersionRequest, request: Request, uow=Depends(get_uow), codec=Depends(get_secret_codec), scope=auth):
    return _tasks(uow, codec, request, scope).pause(task_id, data.expected_state_version)


@router.post("/outbound-tasks/{task_id}/resume")
def resume_task(task_id: str, data: StateVersionRequest, request: Request, uow=Depends(get_uow), codec=Depends(get_secret_codec), scope=auth):
    return _tasks(uow, codec, request, scope).resume(task_id, data.expected_state_version)


@router.post("/outbound-tasks/{task_id}/cancel")
async def cancel_task(task_id: str, data: CancelRequest, request: Request, uow=Depends(get_uow), scope=auth):
    return await CancelTaskUseCase(
        uow, request.app.state.hangup_client, scope=scope
    ).execute(
        task_id, data.expected_state_version, data.hangup_active
    )


@router.get("/outbound-tasks/{task_id}/contacts")
def list_contacts(
    task_id: str, status: str | None = None, result_code: str | None = None,
    cursor: str | None = None, limit: int = Query(50, ge=1, le=200),
    uow=Depends(get_uow), scope=auth,
):
    return OutboundQueryUseCase(uow, scope).list_contacts(task_id, status, result_code, cursor, limit)


@router.get("/outbound-tasks/{task_id}/calls")
def list_calls(
    task_id: str, status: str | None = None, result_code: str | None = None,
    contact_id: str | None = None, cursor: str | None = None,
    limit: int = Query(50, ge=1, le=200), uow=Depends(get_uow), scope=auth,
):
    return OutboundQueryUseCase(uow, scope).list_calls(task_id, status, result_code, contact_id, cursor, limit)


@router.get("/task-contacts/{contact_id}")
def get_contact(contact_id: str, uow=Depends(get_uow), scope=auth):
    return OutboundQueryUseCase(uow, scope).get_contact(contact_id)


@router.get("/calls/{call_id}")
def get_call(call_id: str, uow=Depends(get_uow), scope=auth):
    return OutboundQueryUseCase(uow, scope).get_call(call_id)
