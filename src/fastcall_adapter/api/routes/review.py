from fastapi import APIRouter, Depends, Request

from fastcall_adapter.api.dependencies import admin_actor, get_uow
from fastcall_adapter.api.schemas import ReviewRequest
from fastcall_adapter.application.call_checks import CallCheckUseCase


router = APIRouter(prefix="/adminapi/v1", tags=["outbound-admin"])


@router.post("/calls/{call_id}/review")
async def review_call(
    call_id: str, data: ReviewRequest, request: Request,
    uow=Depends(get_uow), actor=Depends(admin_actor),
):
    lifecycle = request.app.state.cell_lifecycle
    return await CallCheckUseCase(
        uow, request.app.state.freeswitch_gateway,
        cell_id=request.app.state.cell_id,
        freeswitch_instance_id=request.app.state.freeswitch_instance_id,
        cell_registration=lifecycle.registration if lifecycle is not None else None,
    ).review(call_id, data.model_dump(), actor)
