from fastapi import APIRouter, Depends

from fastcall.api.dependencies import admin_actor, get_uow
from fastcall.api.requests import GlobalDialQuotaRequest
from fastcall.application.global_dial_quota import GlobalDialQuotaUseCase


router = APIRouter(prefix="/adminapi/v1", tags=["outbound-admin"])


@router.get("/dial-quota")
def get_dial_quota(uow=Depends(get_uow), _=Depends(admin_actor)):
    return GlobalDialQuotaUseCase(uow).get()


@router.put("/dial-quota")
def update_dial_quota(
    payload: GlobalDialQuotaRequest, uow=Depends(get_uow), actor=Depends(admin_actor)
):
    return GlobalDialQuotaUseCase(uow).update(
        payload.max_concurrent_calls,
        payload.calls_per_minute,
        payload.expected_quota_version,
        actor,
    )
