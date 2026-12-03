from fastapi import APIRouter, Depends, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import Field

from fastcall.api.console.auth import (
    ConsoleSession,
    console_admin_session,
    console_admin_write_session,
)
from fastcall.api.dependencies import get_uow
from fastcall.api.requests import RequestModel
from fastcall.application.credential_admin import CredentialAdminUseCase


router = APIRouter(prefix="/console/api/v1")


class CreateCredentialRequest(RequestModel):
    kind: str = "tenant"
    name: str = Field(min_length=1, max_length=255)


class BindWebhookSecretRequest(RequestModel):
    secret_ref: str = Field(min_length=1, max_length=255)


@router.get("/credentials")
def list_credentials(
    uow=Depends(get_uow), session: ConsoleSession = Depends(console_admin_session)
):
    return {"items": CredentialAdminUseCase(uow, session.scope).list_credentials()}


@router.post("/credentials", status_code=201)
def create_credential(
    payload: CreateCredentialRequest, request: Request, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_admin_write_session),
):
    result = CredentialAdminUseCase(
        uow, session.scope, secret_codec=request.app.state.secret_codec
    ).create_credential(payload.kind, payload.name, session.actor)
    return JSONResponse(jsonable_encoder(result), status_code=201, headers={"Cache-Control": "no-store"})


@router.post("/credentials/{credential_id}/revoke")
def revoke_credential(
    credential_id: str, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_admin_write_session),
):
    return CredentialAdminUseCase(uow, session.scope).revoke_credential(
        credential_id, session.actor
    )


@router.post("/credentials/{credential_id}/rotate")
def rotate_credential(
    credential_id: str, request: Request, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_admin_write_session),
):
    result = CredentialAdminUseCase(
        uow, session.scope, secret_codec=request.app.state.secret_codec
    ).rotate_credential(credential_id, session.actor)
    return JSONResponse(jsonable_encoder(result), headers={"Cache-Control": "no-store"})


@router.post("/credentials/{credential_id}/token")
def reveal_credential(
    credential_id: str, request: Request, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_admin_write_session),
):
    result = CredentialAdminUseCase(
        uow, session.scope, secret_codec=request.app.state.secret_codec
    ).reveal_credential(credential_id, session.actor)
    return JSONResponse(jsonable_encoder(result), headers={"Cache-Control": "no-store"})


@router.get("/webhook-credentials")
def list_webhook_credentials(
    uow=Depends(get_uow), session: ConsoleSession = Depends(console_admin_session)
):
    return {"items": CredentialAdminUseCase(uow, session.scope).list_webhook_secrets()}


@router.post("/webhook-credentials", status_code=201)
def bind_webhook_credential(
    payload: BindWebhookSecretRequest, request: Request, uow=Depends(get_uow),
    session: ConsoleSession = Depends(console_admin_write_session),
):
    return CredentialAdminUseCase(uow, session.scope).bind_webhook_secret(
        payload.secret_ref, request.app.state.settings.webhook_secret_refs
    )
