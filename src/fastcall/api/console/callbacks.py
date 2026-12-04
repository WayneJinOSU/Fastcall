import os

from fastapi import APIRouter, Depends, Request
from pydantic import Field

from fastcall.api.console.auth import (
    ConsoleSession,
    console_admin_write_session,
    console_operator_write_session,
    console_session,
)
from fastcall.api.dependencies import get_secret_codec, get_uow
from fastcall.api.requests import RequestModel
from fastcall.application.callback_admin import CallbackAdminUseCase
from fastcall.application.webhook_delivery import ResetWebhookDeliveryUseCase
from fastcall.infrastructure.webhooks.security import CallbackPolicy, SecureWebhookSender


router = APIRouter(prefix="/console/api/v1")


class EndpointRequest(RequestModel):
    url: str = Field(min_length=1, max_length=2048)


def _use_case(uow, session, secret_codec=None):
    return CallbackAdminUseCase(uow, session.scope, secret_codec=secret_codec)


def _sender():
    policy = CallbackPolicy(
        allowed_hostnames=_csv("FASTCALL_CALLBACK_ALLOWED_HOSTNAMES"),
        allowed_cidrs=_csv("FASTCALL_CALLBACK_ALLOWED_CIDRS"),
    )
    return SecureWebhookSender(policy)


def _csv(name):
    return tuple(item.strip() for item in os.getenv(name, "").split(",") if item.strip())


@router.get("/callback/overview")
def overview(uow=Depends(get_uow), session: ConsoleSession = Depends(console_session)):
    return _use_case(uow, session).overview()


@router.post("/callback/endpoints", status_code=201)
def add_endpoint(
    payload: EndpointRequest, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_admin_write_session),
):
    return _use_case(uow, session).add_endpoint(payload.url, session.actor)


@router.delete("/callback/endpoints/{endpoint_id}")
def delete_endpoint(
    endpoint_id: str, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_admin_write_session),
):
    return _use_case(uow, session).delete_endpoint(endpoint_id, session.actor)


@router.post("/callback/secret")
def rotate_secret(
    uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_admin_write_session),
    secret_codec=Depends(get_secret_codec),
):
    return _use_case(uow, session, secret_codec).generate_or_rotate_secret(session.actor)


@router.post("/callback/endpoints/{endpoint_id}/test")
async def test_endpoint(
    endpoint_id: str, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_admin_write_session),
    secret_codec=Depends(get_secret_codec),
):
    return await _use_case(uow, session, secret_codec).test_endpoint(
        endpoint_id, _sender(), session.actor
    )


@router.get("/callback/issues")
def issues(uow=Depends(get_uow), session: ConsoleSession = Depends(console_session)):
    return _use_case(uow, session).issues()


@router.get("/outbound-tasks/{task_id}/webhook-deliveries")
def deliveries(
    task_id: str, status: str | None = None, offset: int = 0,
    uow=Depends(get_uow), session: ConsoleSession = Depends(console_session),
):
    return {"items": _use_case(uow, session).list_deliveries(task_id, status=status, offset=offset)}


@router.post("/webhook-deliveries/{delivery_id}/reset")
def reset_delivery(
    delivery_id: str, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_operator_write_session),
):
    return ResetWebhookDeliveryUseCase(uow, scope=session.scope).execute(delivery_id)
